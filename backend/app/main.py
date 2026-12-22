from datetime import date, datetime, timedelta, timezone
from itertools import combinations
import secrets
import re
import math
import time
import os
from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session, selectinload
from .database import Base, engine, get_db
from .data_sources import ESPN_OTHER_LEAGUES, ESPN_SOCCER_LEAGUES, PROVIDERS, ProviderError, sportapi_leagues, sportapi_scoreboard, normalize_sportapi_scoreboard, espn_event_odds, espn_league_event_odds, espn_league_scoreboard, espn_scoreboard, normalize_espn_scoreboard, event_weather, mlb_player_stats, mlb_scoreboard, mlb_team_roster, ncaa_basketball_data, nhl_data, nflverse_data, normalize_espn_odds, normalize_ncaab_scoreboard, normalize_ncaab_stats, normalize_espn_ncaab_boxscore, espn_ncaab_event_summary, normalize_nhl_boxscore, normalize_nhl_leaders, normalize_nhl_player_landing, normalize_nhl_roster, normalize_nhl_scoreboard, normalize_nfl_rows, scoreboard, sportscore_data
from .models import DataObservation, HistoricalMarketOutcome, HistoricalMoneylineOutcome, MarketOddsSnapshot, MoneylineParlay, MoneylineParlayLeg, Pick, PickOddsSnapshot
from .venues import annotate_roof_status, find_venue
from .schemas import (
    BacktestSummary, DataObservationCreate, DataObservationImport, DataObservationRead, HistoricalMarketImport, HistoricalMoneylineImport, MoneylineParlayCreate, MoneylineParlayRead, PickCreate, PickRead, StraightBacktestSummary,
    SettleRequest, STAKE_BY_TIER, OddsSnapshotCreate, OddsSnapshotRead, ClosingLineValueSummary,
)

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Edgewise Picks API", version="0.2.0")

allowed_origins = [
    origin.strip()
    for origin in os.getenv(
        "FRONTEND_ORIGINS",
        "https://jbreit11.github.io,http://localhost:5173",
    ).split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def parse_observation_datetime(value):
    if value is None or isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    raise ValueError("Observation timestamps must be ISO-formatted datetimes.")


def persist_observations(db: Session, observations, batch_size: int = 400) -> tuple[int, int]:
    """Upsert latest source observations in bounded batches to prevent table and query blowups.

    A stable source_record_id represents the latest known value for that metric. If the
    provider changes the value, the row is updated; unchanged refreshes only advance its
    observed_at timestamp. Historical game outcomes remain in their dedicated backtest
    tables rather than creating millions of duplicate live-stat snapshots.
    """
    rows = [row.model_dump() if hasattr(row, "model_dump") else dict(row) for row in observations]
    inserted = 0
    refreshed_or_updated = 0
    for offset in range(0, len(rows), batch_size):
        batch = rows[offset:offset + batch_size]
        record_ids = {str(row["source_record_id"]).strip() for row in batch}
        sources = {str(row["source"]).strip().lower() for row in batch}
        stored = db.execute(
            select(DataObservation)
            .where(
                DataObservation.source_record_id.in_(record_ids),
                DataObservation.source.in_(sources),
            )
            .order_by(DataObservation.observed_at.desc())
        ).scalars().all()
        latest = {}
        for record in stored:
            key = (
                record.sport, record.entity_type, record.entity_id,
                record.metric, record.source, record.source_record_id,
            )
            latest.setdefault(key, record)
        new_records = []
        for row in batch:
            observed_at = as_utc(parse_observation_datetime(row["observed_at"]))
            event_start_at = parse_observation_datetime(row.get("event_start_at"))
            if event_start_at is not None:
                event_start_at = as_utc(event_start_at)
            key = (
                row["sport"].strip().lower(), row["entity_type"], row["entity_id"].strip(),
                row["metric"].strip().lower(), row["source"].strip().lower(),
                row["source_record_id"].strip(),
            )
            existing = latest.get(key)
            values = {
                "league": (row.get("league") or "").strip(),
                "event_key": (row.get("event_key") or "").strip(),
                "event_start_at": event_start_at,
                "entity_name": (row.get("entity_name") or "").strip(),
                "value_number": row.get("value_number"),
                "value_text": row.get("value_text"),
                "unit": (row.get("unit") or "").strip(),
                "observed_at": observed_at,
                "context": row.get("context") or {},
            }
            if existing is not None:
                for field, value in values.items():
                    setattr(existing, field, value)
                refreshed_or_updated += 1
                continue
            record = DataObservation(
                sport=key[0], entity_type=key[1], entity_id=key[2],
                metric=key[3], source=key[4], source_record_id=key[5],
                **values,
            )
            new_records.append(record)
            latest[key] = record
            inserted += 1
        if new_records:
            db.add_all(new_records)
        db.commit()
    return inserted, refreshed_or_updated




def persist_market_odds(db: Session, quotes) -> tuple[int, int]:
    """Keep a compact price-change history while refreshing unchanged quotes in place."""
    inserted = 0
    refreshed = 0
    rows = [dict(row) for row in quotes]
    if not rows:
        return 0, 0
    base_ids = {str(row["source_record_id"]) for row in rows}
    conditions = []
    for base_id in base_ids:
        conditions.extend([
            MarketOddsSnapshot.source_record_id == base_id,
            MarketOddsSnapshot.source_record_id.like(base_id + "::%"),
        ])
    stored = db.execute(
        select(MarketOddsSnapshot).where(or_(*conditions))
        .order_by(MarketOddsSnapshot.observed_at.desc())
    ).scalars().all()
    history = {}
    for record in stored:
        base_id = record.source_record_id.split("::", 1)[0]
        history.setdefault(base_id, []).append(record)

    for row in rows:
        base_id = str(row["source_record_id"])
        observed_at = as_utc(parse_observation_datetime(row["observed_at"]))
        event_start_at = parse_observation_datetime(row.get("event_start_at"))
        if event_start_at is not None:
            event_start_at = as_utc(event_start_at)
        values = {
            "event_key": row["event_key"], "sport": row["sport"],
            "league": row.get("league", ""), "event_start_at": event_start_at,
            "market_type": row["market_type"], "market_name": row["market_name"],
            "selection": row["selection"], "line_value": row.get("line_value"),
            "odds_american": row["odds_american"], "bookmaker": row["bookmaker"],
            "source": row["source"], "snapshot_type": row.get("snapshot_type", "update"),
            "observed_at": observed_at,
        }
        prior = history.get(base_id, [])
        latest = max(prior, key=lambda item: as_utc(item.observed_at)) if prior else None
        if latest is not None:
            def same_value(current, incoming):
                if isinstance(current, datetime) and isinstance(incoming, datetime):
                    return as_utc(current) == as_utc(incoming)
                return current == incoming

            changed = any(not same_value(getattr(latest, field), value)
                          for field, value in values.items() if field != "observed_at")
            if not changed:
                latest.observed_at = max(as_utc(latest.observed_at), observed_at)
                refreshed += 1
                continue
        record_id = base_id if latest is None else f"{base_id}::{int(observed_at.timestamp() * 1000000)}"
        record = MarketOddsSnapshot(source_record_id=record_id, **values)
        db.add(record)
        history.setdefault(base_id, []).append(record)
        inserted += 1
    db.commit()
    return inserted, refreshed



def calculate_elo_ratings(observations, k_factor: float = 20.0, starting_rating: float = 1500.0, as_of: datetime | None = None) -> dict:
    """Build transparent team Elo ratings from completed, normalized event observations."""
    latest = {}
    for row in observations:
        event_key = row.event_key
        metric = row.metric.strip().lower()
        if not event_key or metric not in {"game_status", "home_score", "away_score"}:
            continue
        if as_of is not None and as_utc(row.observed_at) >= as_utc(as_of):
            continue
        key = (event_key, metric)
        if key not in latest or as_utc(row.observed_at) > as_utc(latest[key].observed_at):
            latest[key] = row
    events = {}
    for (event_key, metric), row in latest.items():
        events.setdefault(event_key, {})[metric] = row
    completed = []
    final_states = {"final", "off", "completed", "complete", "game over", "finished"}
    for event_key, parts in events.items():
        status = parts.get("game_status")
        home = parts.get("home_score")
        away = parts.get("away_score")
        if not status or not home or not away:
            continue
        state = (status.value_text or "").strip().lower()
        if state not in final_states and not any(state.startswith(item) for item in ("final", "game over")):
            continue
        if home.value_number is None or away.value_number is None:
            continue
        if home.entity_id == away.entity_id:
            continue
        start = as_utc(home.event_start_at or away.event_start_at or status.observed_at)
        # Pregame ratings must never learn from the target game or any later result.
        if as_of is not None and start >= as_utc(as_of):
            continue
        completed.append((start, event_key, home, away))
    completed.sort(key=lambda item: (item[0], item[1]))
    ratings = {}
    names = {}
    games_played = {}
    team_game_history = {}
    for game_start, event_key, home, away in completed:
        home_id, away_id = home.entity_id, away.entity_id
        home_rating = ratings.get(home_id, starting_rating)
        away_rating = ratings.get(away_id, starting_rating)
        home_score, away_score = home.value_number, away.value_number
        expected_home = 1 / (1 + 10 ** ((away_rating - home_rating) / 400))
        actual_home = 1.0 if home_score > away_score else 0.0 if home_score < away_score else 0.5
        margin = abs(home_score - away_score)
        margin_multiplier = 1.0 if margin == 0 else (2.2 / (abs(home_rating - away_rating) * 0.001 + 2.2)) * math.log(margin + 1)
        adjustment = k_factor * margin_multiplier * (actual_home - expected_home)
        ratings[home_id] = home_rating + adjustment
        ratings[away_id] = away_rating - adjustment
        names[home_id] = home.entity_name or home_id
        names[away_id] = away.entity_name or away_id
        games_played[home_id] = games_played.get(home_id, 0) + 1
        games_played[away_id] = games_played.get(away_id, 0) + 1
        margin_home = float(home_score - away_score)
        team_game_history.setdefault(home_id, []).append({
            "date": game_start, "won": 1 if margin_home > 0 else 0,
            "draw": 1 if margin_home == 0 else 0, "point_diff": margin_home,
        })
        team_game_history.setdefault(away_id, []).append({
            "date": game_start, "won": 1 if margin_home < 0 else 0,
            "draw": 1 if margin_home == 0 else 0, "point_diff": -margin_home,
        })
    teams = []
    for team_id, rating in ratings.items():
        recent = team_game_history.get(team_id, [])[-5:]
        teams.append({
            "team_id": team_id, "team": names.get(team_id, team_id),
            "elo": round(rating, 1), "games_played": games_played.get(team_id, 0),
            "last_five_games": len(recent),
            "last_five_win_rate_percent": round(sum(game["won"] for game in recent) / len(recent) * 100, 2) if recent else None,
            "last_five_draw_rate_percent": round(sum(game["draw"] for game in recent) / len(recent) * 100, 2) if recent else None,
            "last_five_average_point_differential": round(sum(game["point_diff"] for game in recent) / len(recent), 2) if recent else None,
            "last_game_at": recent[-1]["date"].isoformat() if recent else None,
            "rating_note": "Preseason baseline is 1500; ratings are relative to this imported completed-game sample. Recent form is descriptive, not a calibrated forecast.",
        })
    teams.sort(key=lambda item: item["elo"], reverse=True)
    return {
        "games_included": len(completed),
        "draws": sum(1 for _, _, home, away in completed if home.value_number == away.value_number),
        "draw_rate_percent": round(sum(1 for _, _, home, away in completed if home.value_number == away.value_number) / len(completed) * 100, 2) if completed else 0.0,
        "teams_rated": len(teams),
        "first_game_at": completed[0][0].isoformat() if completed else None,
        "latest_game_at": completed[-1][0].isoformat() if completed else None,
        "ratings_as_of": as_utc(as_of).isoformat() if as_of is not None else None,
        "k_factor": k_factor,
        "starting_rating": starting_rating,
        "teams": teams,
        "warning": "Exploratory Elo only. Ratings are not calibrated betting probabilities, and incomplete or biased game history can materially distort them.",
    }


def evaluate_elo_walk_forward(observations, minimum_training_games: int = 5, holdout_games: int = 100) -> dict:
    """Evaluate two-way Elo predictions chronologically; each test prediction uses prior games only."""
    latest = {}
    for row in observations:
        metric = row.metric.strip().lower()
        if not row.event_key or metric not in {"game_status", "home_score", "away_score"}:
            continue
        key = (row.event_key, metric)
        if key not in latest or as_utc(row.observed_at) > as_utc(latest[key].observed_at):
            latest[key] = row

    grouped = {}
    for (event_key, metric), row in latest.items():
        grouped.setdefault(event_key, {})[metric] = row

    games = []
    final_states = {"final", "off", "completed", "complete", "game over", "finished"}
    for event_key, parts in grouped.items():
        status, home, away = parts.get("game_status"), parts.get("home_score"), parts.get("away_score")
        if not status or not home or not away:
            continue
        state = (status.value_text or "").strip().lower()
        if state not in final_states and not any(state.startswith(prefix) for prefix in ("final", "game over")):
            continue
        if home.value_number is None or away.value_number is None or home.entity_id == away.entity_id:
            continue
        start = as_utc(home.event_start_at or away.event_start_at or status.observed_at)
        games.append((start, event_key, home, away))
    games.sort(key=lambda item: (item[0], item[1]))

    if len(games) <= holdout_games:
        return {
            "games_available": len(games), "training_games": 0, "holdout_games_requested": holdout_games,
            "evaluated_games": 0, "skipped_insufficient_history": len(games),
            "status": "insufficient_history",
            "note": "A chronological training period and a separate holdout period are both required.",
        }

    # Keep the chronological split on a kickoff boundary. If the requested
    # holdout starts midway through a simultaneous slate, move the entire slate
    # into holdout rather than training on one game's result before predicting another.
    holdout_start_index = len(games) - holdout_games
    holdout_start_at = games[holdout_start_index][0]
    training = [game for game in games if game[0] < holdout_start_at]
    holdout = [game for game in games if game[0] >= holdout_start_at]
    if not training:
        return {
            "games_available": len(games), "training_games": 0,
            "holdout_games_requested": holdout_games, "holdout_games_actual": len(holdout),
            "evaluated_games": 0,
            "skipped_insufficient_history": len(games),
            "status": "insufficient_history",
            "note": "The requested holdout boundary leaves no earlier kickoff batches for training.",
        }
    ratings, games_played = {}, {}
    def update_batch(batch):
        # All games sharing a kickoff timestamp must use the same pregame ratings.
        # Apply their rating changes together so one simultaneous result cannot leak
        # into another game's training state or holdout prediction.
        rating_deltas = {}
        game_counts = {}
        for _, _, home, away in batch:
            home_id, away_id = home.entity_id, away.entity_id
            home_rating = ratings.get(home_id, 1500.0)
            away_rating = ratings.get(away_id, 1500.0)
            expected = 1 / (1 + 10 ** ((away_rating - home_rating) / 400))
            actual = 1.0 if home.value_number > away.value_number else 0.0 if home.value_number < away.value_number else 0.5
            margin = abs(home.value_number - away.value_number)
            multiplier = 1.0 if margin == 0 else (2.2 / (abs(home_rating - away_rating) * 0.001 + 2.2)) * math.log(margin + 1)
            adjustment = 20.0 * multiplier * (actual - expected)
            rating_deltas[home_id] = rating_deltas.get(home_id, 0.0) + adjustment
            rating_deltas[away_id] = rating_deltas.get(away_id, 0.0) - adjustment
            game_counts[home_id] = game_counts.get(home_id, 0) + 1
            game_counts[away_id] = game_counts.get(away_id, 0) + 1
        for team_id, delta in rating_deltas.items():
            ratings[team_id] = ratings.get(team_id, 1500.0) + delta
            games_played[team_id] = games_played.get(team_id, 0) + game_counts[team_id]

    def batches(games):
        batch = []
        batch_start = None
        for game in games:
            if batch and game[0] != batch_start:
                yield batch
                batch = []
            batch_start = game[0]
            batch.append(game)
        if batch:
            yield batch

    for batch in batches(training):
        update_batch(batch)

    predictions = []
    skipped = 0
    for batch in batches(holdout):
        for start, event_key, home, away in batch:
            home_id, away_id = home.entity_id, away.entity_id
            if min(games_played.get(home_id, 0), games_played.get(away_id, 0)) < minimum_training_games:
                skipped += 1
                continue
            home_rating, away_rating = ratings.get(home_id, 1500.0), ratings.get(away_id, 1500.0)
            probability = 1 / (1 + 10 ** ((away_rating - (home_rating + 55.0)) / 400))
            actual = 1.0 if home.value_number > away.value_number else 0.0 if home.value_number < away.value_number else 0.5
            predictions.append({
                "event_key": event_key, "event_start_at": start.isoformat(),
                "home_probability_percent": round(probability * 100, 2),
                "actual_home_result": actual,
            })
        update_batch(batch)

    count = len(predictions)
    if not count:
        return {
            "games_available": len(games), "training_games": len(training),
            "holdout_games_requested": holdout_games, "holdout_games_actual": len(holdout),
            "evaluated_games": 0,
            "skipped_insufficient_history": skipped, "status": "insufficient_team_history",
            "note": "No holdout games met the minimum prior-game requirement for both teams.",
        }
    brier = sum((item["home_probability_percent"] / 100 - item["actual_home_result"]) ** 2 for item in predictions) / count
    baseline_brier = sum((0.5 - item["actual_home_result"]) ** 2 for item in predictions) / count
    log_loss = -sum(
        item["actual_home_result"] * math.log(min(max(item["home_probability_percent"] / 100, 1e-12), 1 - 1e-12))
        + (1 - item["actual_home_result"]) * math.log(1 - min(max(item["home_probability_percent"] / 100, 1e-12), 1 - 1e-12))
        for item in predictions
    ) / count
    decisive = [item for item in predictions if item["actual_home_result"] != 0.5]
    decisive_accuracy = sum(
        (item["home_probability_percent"] >= 50 and item["actual_home_result"] == 1)
        or (item["home_probability_percent"] < 50 and item["actual_home_result"] == 0)
        for item in decisive
    ) / len(decisive) if decisive else 0.0
    calibration_bins = []
    calibration_error = 0.0
    for lower in range(0, 100, 10):
        upper = lower + 10
        bucket = [
            item for item in predictions
            if lower <= item["home_probability_percent"] < upper
            or (upper == 100 and item["home_probability_percent"] == 100)
        ]
        if not bucket:
            continue
        predicted = sum(item["home_probability_percent"] / 100 for item in bucket) / len(bucket)
        observed = sum(item["actual_home_result"] for item in bucket) / len(bucket)
        calibration_error += len(bucket) / count * abs(predicted - observed)
        calibration_bins.append({
            "probability_range": f"{lower}-{upper}%",
            "games": len(bucket),
            "mean_predicted_home_win_probability_percent": round(predicted * 100, 2),
            "observed_home_result_rate_percent": round(observed * 100, 2),
        })
    tie_games = sum(item["actual_home_result"] == 0.5 for item in predictions)
    return {
        "games_available": len(games), "training_games": len(training),
        "holdout_games_requested": holdout_games, "holdout_games_actual": len(holdout),
        "evaluated_games": count,
        "skipped_insufficient_history": skipped,
        "brier_score": round(brier, 5), "coin_flip_baseline_brier_score": round(baseline_brier, 5),
        "brier_improvement_vs_baseline_percent": round((baseline_brier - brier) / baseline_brier * 100, 2) if baseline_brier else 0.0,
        "log_loss": round(log_loss, 5),
        "directional_accuracy_percent": round(decisive_accuracy * 100, 2),
        "decisive_games": len(decisive), "tie_games": tie_games,
        "expected_calibration_error": round(calibration_error, 5),
        "calibration_bins": calibration_bins,
        "status": "evaluated", "predictions": predictions,
        "note": "Chronological walk-forward holdout: each prediction uses only earlier completed games. Directional accuracy excludes ties; Brier score and calibration treat a tie as half a home win. This is an exploratory two-way Elo test, not proof of profitability or calibrated betting value.",
    }

def wilson_interval_percent(wins: int, losses: int) -> tuple[float, float]:
    """95% Wilson score interval for win rate; pushes are excluded."""
    n = wins + losses
    if n == 0:
        return 0.0, 0.0
    z = 1.96
    p = wins / n
    denominator = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denominator
    margin = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / denominator
    return round(max(0.0, center - margin) * 100, 2), round(min(1.0, center + margin) * 100, 2)


def decimal_odds(american: int) -> float:
    return 1 + (american / 100 if american > 0 else 100 / abs(american))


def combined_american_odds(legs) -> int:
    combined_decimal = 1.0
    for leg in legs:
        combined_decimal *= decimal_odds(leg.odds_american)
    if combined_decimal >= 2:
        return round((combined_decimal - 1) * 100)
    return round(-100 / (combined_decimal - 1))


@app.get("/health")
def health():
    return {"status": "ok", "service": "edgewise-api"}


@app.post("/api/data/observations/import", status_code=status.HTTP_201_CREATED)
def import_data_observations(
    payload: DataObservationImport,
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Secure, deduplicated ingestion point for normalized team/player/event metrics."""
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Sports data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid sports data import key is required.")

    inserted, skipped = persist_observations(db, payload.observations)
    return {"imported": inserted, "skipped_duplicates": skipped, "existing_records_refreshed_or_updated": skipped}


FRESHNESS_POLICY_SECONDS = {
    "live_score": 120,
    "score": 120,
    "game_status": 120,
    "home_score": 120,
    "away_score": 120,
    "injury_status": 1800,
    "injuries": 1800,
    "practice_status": 1800,
    "report_status": 1800,
    "injury_type": 1800,
    "body_part": 1800,
    "depth_chart_position": 21600,
    "roster_status": 21600,
    "lineup": 1800,
    "starting_lineup": 1800,
    "weather": 3600,
    "forecast": 3600,
    "standings": 21600,
    "player_stats": 86400,
    "team_stats": 86400,
    "season_stats": 86400,
    "schedule": 86400,
}




@app.get("/api/analysis/team-ratings")
def get_team_ratings(
    sport: str = Query(pattern="^(nfl|ncaab|nhl|football|basketball|hockey|baseball|soccer)$"),
    league: str | None = Query(default=None, min_length=1, max_length=100),
    as_of: datetime | None = Query(default=None, description="Only completed games strictly before this timestamp are included."),
    limit: int = Query(default=50000, ge=1, le=100000),
    db: Session = Depends(get_db),
):
    """Return exploratory Elo ratings using only results available before the requested cutoff."""
    query = select(DataObservation).where(
        DataObservation.sport == sport,
        DataObservation.metric.in_(["game_status", "home_score", "away_score"]),
    )
    if league:
        query = query.where(DataObservation.league == league)
    if as_of is not None:
        query = query.where(
            DataObservation.event_start_at < as_utc(as_of),
            DataObservation.observed_at < as_utc(as_of),
        )
    observations = db.execute(query.order_by(DataObservation.observed_at.desc()).limit(limit)).scalars().all()
    result = calculate_elo_ratings(observations, as_of=as_of)
    result.update({"sport": sport, "league": league, "checked_at": datetime.now(timezone.utc).isoformat(),
                   "source_observations": len(observations)})
    return result



@app.get("/api/analysis/elo-backtest")
def get_elo_walk_forward_backtest(
    sport: str = Query(pattern="^(nfl|ncaab|nhl|football|basketball|hockey|baseball|soccer)$"),
    league: str | None = Query(default=None, min_length=1, max_length=100),
    minimum_training_games: int = Query(default=5, ge=1, le=30),
    holdout_games: int = Query(default=100, ge=10, le=5000),
    db: Session = Depends(get_db),
):
    """Chronologically test two-way Elo predictions on the latest completed games."""
    query = select(DataObservation).where(
        DataObservation.sport == sport,
        DataObservation.metric.in_(["game_status", "home_score", "away_score"]),
    )
    if league:
        query = query.where(DataObservation.league == league)
    # Bound the scan to the most recent event history. Sorting by event kickoff
    # prevents old, frequently refreshed observations from crowding recent games
    # out of the 100k-row window; the evaluator re-sorts games chronologically.
    observations = db.execute(
        query.order_by(DataObservation.event_start_at.desc().nullslast(), DataObservation.observed_at.desc())
        .limit(100000)
    ).scalars().all()
    result = evaluate_elo_walk_forward(observations, minimum_training_games, holdout_games)
    result.update({
        "sport": sport, "league": league,
        "minimum_training_games_per_team": minimum_training_games,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "eligible_for_pick_ranking": False,
    })
    return result


@app.get("/api/analysis/matchup")
def analyze_matchup(
    sport: str = Query(pattern="^(nfl|ncaab|nhl|football|basketball|hockey|baseball|soccer)$"),
    league: str | None = Query(default=None, min_length=1, max_length=100),
    home_team_id: str = Query(min_length=1, max_length=180),
    away_team_id: str = Query(min_length=1, max_length=180),
    home_odds_american: int | None = Query(default=None),
    away_odds_american: int | None = Query(default=None),
    draw_odds_american: int | None = Query(default=None, description="Required with both team prices for a three-way soccer market."),
    event_start_at: datetime = Query(description="Scheduled start time; model history is cut off strictly before this event."),
    minimum_games: int = Query(default=5, ge=1, le=30),
    db: Session = Depends(get_db),
):
    """Estimate a pregame Elo baseline without allowing future or target-game results into ratings."""
    if home_team_id == away_team_id:
        raise HTTPException(status_code=400, detail="Home and away teams must be different.")
    for odds in (home_odds_american, away_odds_american, draw_odds_american):
        if odds is not None and (odds == 0 or abs(odds) < 100 or abs(odds) > 100000):
            raise HTTPException(status_code=400, detail="American odds must be at least +100 or -100.")
    query = select(DataObservation).where(
        DataObservation.sport == sport,
        DataObservation.metric.in_(["game_status", "home_score", "away_score"]),
    )
    if league:
        query = query.where(DataObservation.league == league)
    query = query.where(
        DataObservation.event_start_at < as_utc(event_start_at),
        DataObservation.observed_at < as_utc(event_start_at),
    )
    observations = db.execute(query.order_by(DataObservation.observed_at.desc()).limit(100000)).scalars().all()
    rating_data = calculate_elo_ratings(observations, as_of=event_start_at)
    by_id = {team["team_id"]: team for team in rating_data["teams"]}
    home = by_id.get(home_team_id)
    away = by_id.get(away_team_id)
    home_elo = home["elo"] if home else 1500.0
    away_elo = away["elo"] if away else 1500.0
    home_games = home["games_played"] if home else 0
    away_games = away["games_played"] if away else 0
    def days_since_last_game(team):
        if not team or not team.get("last_game_at"):
            return None
        last_start = datetime.fromisoformat(team["last_game_at"])
        return round(max(0.0, (as_utc(event_start_at) - as_utc(last_start)).total_seconds() / 86400), 1)

    home_days_rest = days_since_last_game(home)
    away_days_rest = days_since_last_game(away)
    home_history = {
        "last_game_at": home["last_game_at"] if home else None,
        "days_since_last_game": home_days_rest,
        "last_five_games": home["last_five_games"] if home else 0,
        "last_five_win_rate_percent": home["last_five_win_rate_percent"] if home else None,
        "last_five_average_point_differential": home["last_five_average_point_differential"] if home else None,
        "history_status": "sufficient_sample" if home_games >= minimum_games else "insufficient_sample",
    }
    away_history = {
        "last_game_at": away["last_game_at"] if away else None,
        "days_since_last_game": away_days_rest,
        "last_five_games": away["last_five_games"] if away else 0,
        "last_five_win_rate_percent": away["last_five_win_rate_percent"] if away else None,
        "last_five_average_point_differential": away["last_five_average_point_differential"] if away else None,
        "history_status": "sufficient_sample" if away_games >= minimum_games else "insufficient_sample",
    }
    home_advantage = 55.0
    home_share = 1 / (1 + 10 ** ((away_elo - (home_elo + home_advantage)) / 400))
    draw_probability = rating_data["draw_rate_percent"] / 100 if sport == "soccer" else 0.0
    home_probability = home_share * (1 - draw_probability)
    away_probability = (1 - home_share) * (1 - draw_probability)
    market = None
    edge = None
    enough_history = home_games >= minimum_games and away_games >= minimum_games
    if home_odds_american is not None and away_odds_american is not None and (sport != "soccer" or draw_odds_american is not None):
        def implied(odds):
            return 100 / (odds + 100) if odds > 0 else abs(odds) / (abs(odds) + 100)
        raw_home, raw_away = implied(home_odds_american), implied(away_odds_american)
        raw_draw = implied(draw_odds_american) if sport == "soccer" else 0.0
        total = raw_home + raw_away + raw_draw
        market = {
            "home_no_vig_probability_percent": round(raw_home / total * 100, 2),
            "away_no_vig_probability_percent": round(raw_away / total * 100, 2),
            "draw_no_vig_probability_percent": round(raw_draw / total * 100, 2) if sport == "soccer" else None,
            "overround_percent": round((total - 1) * 100, 2),
        }
        # Do not display a numeric model estimate or apparent edge when either
        # team lacks the minimum historical sample. The neutral 1500 fallback
        # is useful internally, but it is not evidence about an unknown team.
        if enough_history:
            edge = {
                "home_percentage_points": round(home_probability * 100 - raw_home / total * 100, 2),
                "away_percentage_points": round(away_probability * 100 - raw_away / total * 100, 2),
                "draw_percentage_points": round(draw_probability * 100 - raw_draw / total * 100, 2) if sport == "soccer" else None,
            }
    research_ready = enough_history and market is not None
    return {
        "sport": sport,
        "league": league,
        "home_team": {"team_id": home_team_id, "elo": round(home_elo, 1), "games_played": home_games,
                      **home_history,
                      "model_win_probability_percent": round(home_probability * 100, 2) if enough_history else None},
        "away_team": {"team_id": away_team_id, "elo": round(away_elo, 1), "games_played": away_games,
                      **away_history,
                      "model_win_probability_percent": round(away_probability * 100, 2) if enough_history else None},
        "history_coverage": {
            "minimum_games_per_team": minimum_games,
            "home_games_available": home_games,
            "away_games_available": away_games,
            "both_teams_meet_minimum": enough_history,
            "home_days_since_last_game": home_days_rest,
            "away_days_since_last_game": away_days_rest,
            "rest_gap_days_home_minus_away": round(home_days_rest - away_days_rest, 1)
                if home_days_rest is not None and away_days_rest is not None else None,
            "limiting_team": None if enough_history else (
                "both" if home_games < minimum_games and away_games < minimum_games
                else "home" if home_games < minimum_games else "away"
            ),
        },
        "draw_probability_percent": round(draw_probability * 100, 2) if sport == "soccer" else None,
        "historical_draw_rate_percent": rating_data["draw_rate_percent"] if sport == "soccer" else None,
        "home_advantage_elo_points": home_advantage,
        "event_start_at": as_utc(event_start_at).isoformat(),
        "ratings_as_of": rating_data["ratings_as_of"],
        "market": market,
        "estimated_edge_percentage_points": edge,
        # Elo is a transparent baseline, not a validated probability model. Keep it
        # out of automated pick ranking until chronological calibration and holdout
        # performance gates have been implemented and passed.
        "research_ready": research_ready,
        "eligible_for_pick_ranking": False,
        "ranking_blockers": [
            "probabilities_not_yet_calibrated",
            "no_untouched_model_holdout_validation",
            "no_sport_specific_feature_validation",
        ],
        "status": "research_only_ready" if research_ready else "insufficient_history_or_market_prices",
        "minimum_games_per_team": minimum_games,
        "games_in_source_sample": rating_data["games_included"],
        "model_warning": "Exploratory Elo baseline only; not calibrated for betting. Historical results are strictly limited to games before event_start_at, but incomplete coverage and the fixed home advantage can still distort estimates. Model probabilities and apparent edges are withheld unless both teams meet minimum_games; an unknown team is not assigned a misleading neutral-rating estimate. No bet is recommended by this endpoint.",
    }





@app.get("/api/data/sportapi/{sport}/leagues")
def get_sportapi_leagues(
    sport: str = Path(pattern="^(soccer|basketball|hockey)$"),
):
    """Fetch SportAPI's live league catalog, including international competitions."""
    try:
        return sportapi_leagues(sport)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/data/sportapi/{sport}/scoreboard")
def get_sportapi_scoreboard(
    sport: str = Path(pattern="^(soccer|basketball|hockey)$"),
    date_value: str = Query(alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    league: str | None = Query(default=None, max_length=80),
    timezone_name: str = Query(default="America/Chicago", alias="tz", max_length=80),
):
    """Fetch SportAPI scoreboards with optional league and timezone filters."""
    try:
        return sportapi_scoreboard(sport, date_value, league, timezone_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/data/sportapi/{sport}/scoreboard/refresh")
def refresh_sportapi_scoreboard(
    sport: str = Path(pattern="^(soccer|basketball|hockey)$"),
    date_value: str = Query(alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    league: str | None = Query(default=None, max_length=80),
    timezone_name: str = Query(default="America/Chicago", alias="tz", max_length=80),
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Protected ingestion of SportAPI global league results and live score context."""
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Sports data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid sports data import key is required.")
    try:
        result = sportapi_scoreboard(sport, date_value, league, timezone_name)
        observations = normalize_sportapi_scoreboard(result["data"], sport, result["checked_at"])
        inserted, skipped = persist_observations(db, observations)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "provider": result["provider"], "sport": sport, "date": date_value,
        "league_filter": league, "observations_received": len(observations),
        "observations_inserted": inserted, "observations_already_present": skipped,
        "checked_at": result["checked_at"], "source_url": result["source_url"],
        "note": "SportAPI supplies scores/statistics, not bookmaker odds. Quotes must come from a separate permitted odds source.",
    }


@app.get("/api/data/espn/leagues")
def list_espn_leagues():
    """List the current multi-sport and international league catalog."""
    return {
        "soccer": ESPN_SOCCER_LEAGUES,
        **ESPN_OTHER_LEAGUES,
        "note": "League coverage is provider-dependent. Catalog inclusion is a request target, not a guarantee that ESPN publishes current fixtures or odds for every competition.",
    }


@app.get("/api/data/espn/{sport_category}/{league_code}/scoreboard")
def get_espn_league_scoreboard(
    sport_category: str = Path(pattern="^(football|basketball|hockey|baseball|soccer)$"),
    league_code: str = Path(min_length=2, max_length=50),
    date_value: str | None = Query(default=None, alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    """Fetch ESPN scoreboard for an international or domestic league."""
    try:
        return espn_league_scoreboard(sport_category, league_code, date_value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/data/espn/{sport_category}/{league_code}/scoreboard/refresh")
def refresh_espn_league_scoreboard(
    sport_category: str = Path(pattern="^(football|basketball|hockey|baseball|soccer)$"),
    league_code: str = Path(min_length=2, max_length=50),
    date_value: str | None = Query(default=None, alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Protected ingestion of international/domestic league scores and event states."""
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Sports data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid sports data import key is required.")
    try:
        result = espn_league_scoreboard(sport_category, league_code, date_value)
        observations = normalize_espn_scoreboard(
            result["data"], sport_category, league_code, result["checked_at"]
        )
        inserted, skipped = persist_observations(db, observations)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "sport": sport_category, "league": league_code, "provider": result["provider"],
        "events_returned": len(result["data"].get("events", [])),
        "observations_received": len(observations), "observations_inserted": inserted,
        "observations_already_present": skipped, "fetched_at": result["checked_at"],
        "source_url": result["source_url"],
    }



@app.get("/api/data/espn/{sport_category}/{league_code}/odds/{event_id}")
def get_espn_league_event_odds(
    sport_category: str = Path(pattern="^(football|basketball|hockey|baseball|soccer)$"),
    league_code: str = Path(min_length=2, max_length=50),
    event_id: str = Path(min_length=1, max_length=30),
    home_team: str = Query(default="Home", max_length=100),
    away_team: str = Query(default="Away", max_length=100),
    event_start_at: datetime | None = None,
):
    """Fetch market prices for a named domestic or international ESPN league event."""
    try:
        result = espn_league_event_odds(sport_category, league_code, event_id)
        result["normalized_quotes"] = normalize_espn_odds(
            result["data"], sport_category, event_id, home_team, away_team,
            event_start_at.isoformat() if event_start_at else None,
            result["checked_at"], league_code,
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/data/espn/{sport_category}/{league_code}/odds/{event_id}/refresh")
def refresh_espn_league_event_odds(
    sport_category: str = Path(pattern="^(football|basketball|hockey|baseball|soccer)$"),
    league_code: str = Path(min_length=2, max_length=50),
    event_id: str = Path(min_length=1, max_length=30),
    home_team: str = Query(default="Home", max_length=100),
    away_team: str = Query(default="Away", max_length=100),
    event_start_at: datetime | None = None,
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Protected odds ingestion for an international or domestic ESPN league event."""
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Sports data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid sports data import key is required.")
    try:
        result = espn_league_event_odds(sport_category, league_code, event_id)
        quotes = normalize_espn_odds(
            result["data"], sport_category, event_id, home_team, away_team,
            event_start_at.isoformat() if event_start_at else None,
            result["checked_at"], league_code,
        )
        inserted, updated = persist_market_odds(db, quotes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "sport": sport_category, "league": league_code, "event_id": event_id,
        "quotes_received": len(quotes), "quotes_inserted": inserted, "quotes_updated": updated,
        "checked_at": result["checked_at"], "source_url": result["source_url"],
        "note": "Only valid published quotes are stored; no odds are generated when the provider has none.",
    }



@app.post("/api/data/espn/{sport_category}/{league_code}/odds/refresh")
def refresh_espn_league_scoreboard_odds(
    sport_category: str = Path(pattern="^(football|basketball|hockey|baseball|soccer)$"),
    league_code: str = Path(min_length=2, max_length=50),
    date_value: str | None = Query(default=None, alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    max_events: int = Query(default=20, ge=1, le=30),
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Refresh available odds for upcoming games in any supported ESPN league."""
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Sports data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid sports data import key is required.")
    try:
        board = espn_league_scoreboard(sport_category, league_code, date_value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    events = board["data"].get("events", [])
    selected = []
    for event in events:
        competition = (event.get("competitions") or [{}])[0]
        status_data = competition.get("status") or event.get("status") or {}
        status_type = status_data.get("type") or {}
        if status_type.get("completed") is True:
            continue
        competitors = competition.get("competitors") or []
        home = next((team for team in competitors if team.get("homeAway") == "home"), {})
        away = next((team for team in competitors if team.get("homeAway") == "away"), {})
        selected.append({
            "id": str(event.get("id") or ""), "date": event.get("date"),
            "home": (home.get("team") or {}).get("displayName") or "Home",
            "away": (away.get("team") or {}).get("displayName") or "Away",
        })
    selected = [item for item in selected if item["id"].isdigit()][:max_events]
    inserted = updated = events_with_quotes = 0
    failures = []
    for index, event in enumerate(selected):
        try:
            odds_result = espn_league_event_odds(sport_category, league_code, event["id"])
            quotes = normalize_espn_odds(
                odds_result["data"], sport_category, event["id"], event["home"], event["away"],
                event["date"], odds_result["checked_at"], league_code,
            )
            new_count, update_count = persist_market_odds(db, quotes)
            inserted += new_count
            updated += update_count
            if quotes:
                events_with_quotes += 1
        except (ValueError, ProviderError) as exc:
            failures.append({"event_id": event["id"], "reason": str(exc)})
        if index < len(selected) - 1:
            time.sleep(0.25)
    return {
        "sport": sport_category, "league": league_code,
        "events_seen": len(events), "events_checked": len(selected),
        "events_with_odds": events_with_quotes, "quotes_inserted": inserted,
        "quotes_updated": updated, "failures": failures,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "note": "Only published provider quotes are saved. Missing or unsupported markets are not fabricated.",
    }


@app.get("/api/data/espn/{sport}/scoreboard")
def get_espn_scoreboard(
    sport: str = Path(pattern="^(nfl|ncaab|nhl|mlb)$"),
    date_value: str | None = Query(default=None, alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    """Fetch public ESPN scoreboard data to discover current event ids and matchups."""
    try:
        return espn_scoreboard(sport, date_value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/data/espn/{sport}/odds/{event_id}")
def get_espn_event_odds(
    sport: str = Path(pattern="^(nfl|ncaab|nhl|mlb)$"),
    event_id: str = Path(min_length=1, max_length=30),
    home_team: str = Query(default="Home", max_length=100),
    away_team: str = Query(default="Away", max_length=100),
    event_start_at: datetime | None = None,
):
    """Fetch and normalize public ESPN event prices; missing markets remain absent."""
    try:
        result = espn_event_odds(sport, event_id)
        result["normalized_quotes"] = normalize_espn_odds(
            result["data"], sport, event_id, home_team, away_team,
            event_start_at.isoformat() if event_start_at else None, result["checked_at"],
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/data/espn/{sport}/odds/{event_id}/refresh")
def refresh_espn_event_odds(
    sport: str = Path(pattern="^(nfl|ncaab|nhl|mlb)$"),
    event_id: str = Path(min_length=1, max_length=30),
    home_team: str = Query(default="Home", max_length=100),
    away_team: str = Query(default="Away", max_length=100),
    event_start_at: datetime | None = None,
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Protected import of current ESPN moneyline, spread and total quotes."""
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Sports data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid sports data import key is required.")
    try:
        result = espn_event_odds(sport, event_id)
        quotes = normalize_espn_odds(
            result["data"], sport, event_id, home_team, away_team,
            event_start_at.isoformat() if event_start_at else None, result["checked_at"],
        )
        inserted, updated = persist_market_odds(db, quotes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "sport": sport, "event_id": event_id, "provider": result["provider"],
        "quotes_received": len(quotes), "quotes_inserted": inserted,
        "quotes_updated": updated, "checked_at": result["checked_at"],
        "source_url": result["source_url"],
        "note": "Only markets with valid American prices are stored. ESPN coverage and provider availability vary by event.",
    }



@app.post("/api/data/espn/{sport}/odds/refresh")
def refresh_espn_scoreboard_odds(
    sport: str = Path(pattern="^(nfl|ncaab|nhl)$"),
    date_value: str | None = Query(default=None, alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    max_events: int = Query(default=20, ge=1, le=30),
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Refresh odds for upcoming/live games on a date, with a conservative event cap."""
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Sports data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid sports data import key is required.")
    try:
        scoreboard_result = espn_scoreboard(sport, date_value)
    except (ValueError, ProviderError) as exc:
        raise HTTPException(status_code=502 if isinstance(exc, ProviderError) else 400, detail=str(exc)) from exc
    events = scoreboard_result["data"].get("events", [])
    selected = []
    for event in events:
        competition = (event.get("competitions") or [{}])[0]
        status_data = competition.get("status") or event.get("status") or {}
        status_type = status_data.get("type") or {}
        if status_type.get("completed") is True:
            continue
        competitors = competition.get("competitors") or []
        home = next((team for team in competitors if team.get("homeAway") == "home"), {})
        away = next((team for team in competitors if team.get("homeAway") == "away"), {})
        home_team = home.get("team") or {}
        away_team = away.get("team") or {}
        selected.append({
            "id": str(event.get("id") or ""),
            "date": event.get("date"),
            "home": home_team.get("abbreviation") or home_team.get("displayName") or "Home",
            "away": away_team.get("abbreviation") or away_team.get("displayName") or "Away",
        })
    selected = [event for event in selected if event["id"].isdigit()][:max_events]
    total_inserted = 0
    total_updated = 0
    events_with_quotes = 0
    failures = []
    for index, event in enumerate(selected):
        try:
            odds_result = espn_event_odds(sport, event["id"])
            quotes = normalize_espn_odds(
                odds_result["data"], sport, event["id"], event["home"], event["away"],
                event["date"], odds_result["checked_at"],
            )
            inserted, updated = persist_market_odds(db, quotes)
            total_inserted += inserted
            total_updated += updated
            if quotes:
                events_with_quotes += 1
        except (ValueError, ProviderError) as exc:
            failures.append({"event_id": event["id"], "reason": str(exc)})
        if index < len(selected) - 1:
            time.sleep(0.25)
    return {
        "sport": sport, "date": date_value or date.today().isoformat(),
        "events_seen": len(events), "events_checked": len(selected),
        "events_with_odds": events_with_quotes,
        "quotes_inserted": total_inserted, "quotes_updated": total_updated,
        "failures": failures, "checked_at": datetime.now(timezone.utc).isoformat(),
        "note": "Only upcoming/live events within the event cap were checked. Missing odds are not inferred; ESPN coverage and terms are not guaranteed.",
    }



@app.get("/api/odds")
def list_market_odds(
    sport: str | None = None,
    event_key: str | None = None,
    market_type: str | None = Query(default=None, pattern="^(moneyline|spread|total|player_prop)$"),
    bookmaker: str | None = None,
    limit: int = Query(default=200, ge=1, le=2000),
    db: Session = Depends(get_db),
):
    """List the latest stored sportsbook quotes for events and markets."""
    query = select(MarketOddsSnapshot)
    if sport:
        query = query.where(MarketOddsSnapshot.sport == sport.lower())
    if event_key:
        query = query.where(MarketOddsSnapshot.event_key == event_key)
    if market_type:
        query = query.where(MarketOddsSnapshot.market_type == market_type)
    if bookmaker:
        query = query.where(MarketOddsSnapshot.bookmaker == bookmaker)
    rows = db.execute(query.order_by(MarketOddsSnapshot.observed_at.desc()).limit(limit)).scalars().all()
    return [{
        "id": row.id, "event_key": row.event_key, "sport": row.sport,
        "league": row.league, "event_start_at": row.event_start_at,
        "market_type": row.market_type, "market_name": row.market_name,
        "selection": row.selection, "line_value": row.line_value,
        "odds_american": row.odds_american, "bookmaker": row.bookmaker,
        "source": row.source, "snapshot_type": row.snapshot_type,
        "observed_at": as_utc(row.observed_at).isoformat(),
    } for row in rows]



def american_to_decimal(odds: int) -> float:
    """Convert American odds to decimal payout odds."""
    return 1 + (odds / 100 if odds > 0 else 100 / abs(odds))


def american_implied_probability(odds: int) -> float:
    """Raw implied probability before removing sportsbook margin."""
    return 100 / (odds + 100) if odds > 0 else abs(odds) / (abs(odds) + 100)


@app.get("/api/odds/compare")
def compare_market_odds(
    sport: str | None = None,
    event_key: str | None = None,
    market_type: str | None = Query(default=None, pattern="^(moneyline|spread|total|player_prop)$"),
    db: Session = Depends(get_db),
):
    """Compare best currently stored prices and calculate per-book no-vig market baselines.

    Only quotes with matching event, market, line and bookmaker are compared when
    removing vig. Best prices are shown separately and are not mixed into a synthetic
    no-vig probability, which would create a misleading cross-book market.
    """
    query = select(MarketOddsSnapshot)
    if sport:
        query = query.where(MarketOddsSnapshot.sport == sport.strip().lower())
    if event_key:
        query = query.where(MarketOddsSnapshot.event_key == event_key)
    if market_type:
        query = query.where(MarketOddsSnapshot.market_type == market_type)
    # Keep the full filtered quote set before grouping. A hard cap can drop
    # older outcomes from an otherwise valid market and distort best-price or
    # no-vig comparisons when the feed history grows.
    rows = db.execute(query.order_by(MarketOddsSnapshot.observed_at.desc())).scalars().all()

    markets = {}
    freshness_checked_at = datetime.now(timezone.utc)
    freshness_limit_seconds = 900
    for row in rows:
        comparison_line = abs(row.line_value) if row.market_type == "spread" and row.line_value is not None else row.line_value
        key = (row.event_key, row.market_type, row.market_name, comparison_line)
        market = markets.setdefault(key, {
            "event_key": row.event_key, "sport": row.sport, "league": row.league,
            "event_start_at": as_utc(row.event_start_at).isoformat() if row.event_start_at else None,
            "market_type": row.market_type, "market_name": row.market_name,
            "line_value": row.line_value, "selections": {}, "bookmakers": {},
        })
        selection = market["selections"].setdefault(row.selection, {})
        # Keep the newest quote for a selection at each book.
        previous = selection.get(row.bookmaker)
        observed = as_utc(row.observed_at)
        quote_age_seconds = max(0, int((freshness_checked_at - observed).total_seconds()))
        if previous is None or observed > datetime.fromisoformat(previous["observed_at"]):
            selection[row.bookmaker] = {
                "bookmaker": row.bookmaker, "odds_american": row.odds_american,
                "decimal_odds": round(american_to_decimal(row.odds_american), 4),
                "implied_probability_percent": round(american_implied_probability(row.odds_american) * 100, 2),
                "observed_at": observed.isoformat(), "source": row.source,
                "quote_age_seconds": quote_age_seconds,
                "freshness_limit_seconds": freshness_limit_seconds,
                "freshness": "fresh" if quote_age_seconds <= freshness_limit_seconds else "stale",
            }
        book_quotes = market["bookmakers"].setdefault(row.bookmaker, {})
        # Rows are newest-first, so retain the first quote for each book/outcome.
        if row.selection not in book_quotes:
            book_quotes[row.selection] = row

    results = []
    for market in markets.values():
        best_prices = []
        for selection_name, books in market["selections"].items():
            best = max(books.values(), key=lambda quote: quote["decimal_odds"])
            best_prices.append({"selection": selection_name, **best, "books_quoting": len(books)})
        book_baselines = []
        for bookmaker, quotes in market["bookmakers"].items():
            if len(quotes) < 2:
                continue
            # A standard soccer moneyline is a three-way market. Renormalizing
            # only home/away when the draw price is missing creates a false
            # two-way "no-vig" baseline and materially overstates both sides.
            if (market["sport"] == "soccer"
                    and market["market_type"] == "moneyline"
                    and "draw" not in {selection.strip().casefold() for selection in quotes}):
                continue
            probabilities = {selection: american_implied_probability(row.odds_american)
                             for selection, row in quotes.items()}
            total = sum(probabilities.values())
            if total <= 0:
                continue
            oldest_quote_age_seconds = max(
                max(0, int((freshness_checked_at - as_utc(row.observed_at)).total_seconds()))
                for row in quotes.values()
            )
            book_baselines.append({
                "bookmaker": bookmaker,
                "freshness": "fresh" if oldest_quote_age_seconds <= freshness_limit_seconds else "stale",
                "oldest_quote_age_seconds": oldest_quote_age_seconds,
                "freshness_limit_seconds": freshness_limit_seconds,
                "selections": {
                    selection: round(probability / total * 100, 2)
                    for selection, probability in probabilities.items()
                },
                "overround_percent": round((total - 1) * 100, 2),
                "quotes_included": len(probabilities),
            })
        market["best_prices"] = sorted(best_prices, key=lambda item: item["selection"].lower())
        market["book_no_vig_baselines"] = book_baselines
        market["books_with_quotes"] = len(market["bookmakers"])
        del market["selections"]
        del market["bookmakers"]
        results.append(market)
    results.sort(key=lambda item: (item["event_start_at"] or "", item["market_type"], item["market_name"]))
    return {
        "markets": results,
        "markets_returned": len(results),
        "freshness_checked_at": freshness_checked_at.isoformat(),
        "freshness_limit_seconds": freshness_limit_seconds,
        "data_note": "Best prices are the strongest currently stored offers by selection; each quote is labeled fresh or stale. No-vig probabilities are calculated separately within each bookmaker using matched outcomes at the same line. A baseline is labeled stale if any included outcome quote is older than the freshness limit. This is price comparison, not a prediction or bet recommendation; provider coverage varies.",
    }


@app.get("/api/odds/movement")
def get_odds_movement(
    sport: str | None = None,
    event_key: str | None = None,
    bookmaker: str | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
    db: Session = Depends(get_db),
):
    """Summarize observed bookmaker price/line changes from retained quote snapshots."""
    query = select(MarketOddsSnapshot)
    if sport:
        query = query.where(MarketOddsSnapshot.sport == sport.strip().lower())
    if event_key:
        query = query.where(MarketOddsSnapshot.event_key == event_key)
    if bookmaker:
        query = query.where(MarketOddsSnapshot.bookmaker == bookmaker)
    # Do not cap raw snapshots before grouping: a busy feed can otherwise
    # evict the opening quote while retaining the latest quote, corrupting
    # the measured movement for an otherwise valid market.
    rows = db.execute(
        query.order_by(MarketOddsSnapshot.observed_at.desc())
    ).scalars().all()
    groups = {}
    for row in rows:
        quote_identity = row.source_record_id.split("::", 1)[0]
        key = (row.event_key, row.market_type, row.market_name, row.selection,
               row.bookmaker, quote_identity)
        groups.setdefault(key, []).append(row)
    movements = []
    for key, quotes in groups.items():
        ordered = sorted(quotes, key=lambda item: as_utc(item.observed_at))
        first, latest = ordered[0], ordered[-1]
        if len(ordered) < 2 and first.line_value == latest.line_value:
            continue
        movements.append({
            "event_key": latest.event_key, "sport": latest.sport,
            "league": latest.league, "event_start_at": as_utc(latest.event_start_at).isoformat()
                if latest.event_start_at else None,
            "market_type": latest.market_type, "market_name": latest.market_name,
            "selection": latest.selection, "bookmaker": latest.bookmaker,
            "line_value": latest.line_value, "opening_line_value": first.line_value,
            "opening_odds_american": first.odds_american,
            "current_odds_american": latest.odds_american,
            "opening_observed_at": as_utc(first.observed_at).isoformat(),
            "latest_observed_at": as_utc(latest.observed_at).isoformat(),
            "snapshots": len(ordered),
            "price_changed": first.odds_american != latest.odds_american,
            "line_changed": first.line_value != latest.line_value,
            "opening_implied_probability_percent": round(
                american_implied_probability(first.odds_american) * 100, 2),
            "current_implied_probability_percent": round(
                american_implied_probability(latest.odds_american) * 100, 2),
        })
    movements.sort(key=lambda item: item["latest_observed_at"], reverse=True)
    return {
        "movements": movements[:limit],
        "movements_returned": min(len(movements), limit),
        "data_note": "Movement reflects only observed price changes retained by Edgewise after this history feature was deployed. It is not a complete historical opening/closing line feed; older overwritten quotes cannot be reconstructed.",
    }


@app.get("/api/odds/quality")
def get_odds_quality(
    sport: str | None = None,
    league: str | None = None,
    freshness_seconds: int = Query(default=900, ge=60, le=86400),
    db: Session = Depends(get_db),
):
    """Report bookmaker quote coverage and freshness without treating stale prices as actionable."""
    query = select(
        MarketOddsSnapshot.sport,
        MarketOddsSnapshot.league,
        MarketOddsSnapshot.market_type,
        MarketOddsSnapshot.bookmaker,
        func.count(MarketOddsSnapshot.id),
        func.count(func.distinct(MarketOddsSnapshot.event_key)),
        func.min(MarketOddsSnapshot.observed_at),
        func.max(MarketOddsSnapshot.observed_at),
    ).group_by(
        MarketOddsSnapshot.sport, MarketOddsSnapshot.league,
        MarketOddsSnapshot.market_type, MarketOddsSnapshot.bookmaker,
    )
    if sport:
        query = query.where(MarketOddsSnapshot.sport == sport.strip().lower())
    if league:
        query = query.where(MarketOddsSnapshot.league == league.strip())
    now = datetime.now(timezone.utc)
    groups = []
    for sport_name, league_name, market_type, bookmaker, quote_count, event_count, oldest, newest in db.execute(query).all():
        age = max(0, int((now - as_utc(newest)).total_seconds()))
        groups.append({
            "sport": sport_name, "league": league_name, "market_type": market_type,
            "bookmaker": bookmaker, "quotes_stored": quote_count,
            "events_covered": event_count,
            "oldest_quote_at": as_utc(oldest).isoformat(),
            "newest_quote_at": as_utc(newest).isoformat(),
            "newest_quote_age_seconds": age,
            "freshness_limit_seconds": freshness_seconds,
            "freshness": "fresh" if age <= freshness_seconds else "stale",
        })
    groups.sort(key=lambda row: (row["freshness"] != "fresh", row["sport"], row["market_type"], row["bookmaker"]))
    return {
        "groups": groups,
        "groups_returned": len(groups),
        "freshness_limit_seconds": freshness_seconds,
        "data_note": "Freshness describes the newest stored quote in each bookmaker/market group, not every individual quote. Coverage is limited to providers and events actually ingested; a fresh timestamp does not guarantee a complete market.",
    }


@app.get("/api/data/quality")
def get_data_quality(db: Session = Depends(get_db)):
    """Summarize source coverage and flag stale observations by metric family."""
    rows = db.execute(
        select(
            DataObservation.sport,
            DataObservation.source,
            DataObservation.metric,
            func.count(DataObservation.id),
            func.max(DataObservation.observed_at),
        ).group_by(
            DataObservation.sport, DataObservation.source, DataObservation.metric
        )
    ).all()
    now = datetime.now(timezone.utc)
    summary = []
    for sport, source, metric, count, newest in rows:
        newest_utc = as_utc(newest)
        age_seconds = max(0, int((now - newest_utc).total_seconds()))
        metric_key = metric.strip().lower()
        policy = FRESHNESS_POLICY_SECONDS.get(metric_key, 86400)
        summary.append({
            "sport": sport,
            "source": source,
            "metric": metric,
            "observations": count,
            "newest_observed_at": newest_utc.isoformat(),
            "age_seconds": age_seconds,
            "freshness_limit_seconds": policy,
            "freshness": "fresh" if age_seconds <= policy else "stale",
            "used_default_freshness_policy": metric_key not in FRESHNESS_POLICY_SECONDS,
        })
    summary.sort(key=lambda item: (item["freshness"] == "stale", item["sport"], item["source"], item["metric"]))
    return {
        "checked_at": now.isoformat(),
        # Keep "groups" for existing clients and expose "summary" for the
        # Sports Data Center contract. Both keys intentionally reference the
        # same normalized rows to avoid frontend/backend drift.
        "groups": summary,
        "summary": summary,
        "total_observations": sum(item["observations"] for item in summary),
        "fresh_groups": sum(1 for item in summary if item["freshness"] == "fresh"),
        "stale_groups": sum(1 for item in summary if item["freshness"] == "stale"),
        "note": "Freshness thresholds are conservative defaults, not guarantees of provider accuracy. Unknown metrics use a 24-hour default and are flagged.",
    }


@app.get("/api/data/observations", response_model=list[DataObservationRead])
def list_data_observations(
    sport: str | None = None,
    entity_type: str | None = Query(default=None, pattern="^(event|team|player|venue)$"),
    entity_id: str | None = None,
    event_key: str | None = None,
    metric: str | None = None,
    source: str | None = None,
    limit: int = Query(default=100, ge=1, le=1000),
    db: Session = Depends(get_db),
):
    """Read normalized observations with newest values first and source provenance intact."""
    query = select(DataObservation)
    if sport:
        query = query.where(DataObservation.sport == sport.strip().lower())
    if entity_type:
        query = query.where(DataObservation.entity_type == entity_type)
    if entity_id:
        query = query.where(DataObservation.entity_id == entity_id)
    if event_key:
        query = query.where(DataObservation.event_key == event_key)
    if metric:
        query = query.where(DataObservation.metric == metric.strip().lower())
    if source:
        query = query.where(DataObservation.source == source.strip().lower())
    rows = db.execute(
        query.order_by(DataObservation.observed_at.desc(), DataObservation.id.desc()).limit(limit)
    ).scalars().all()
    return rows


@app.get("/api/data/players")
def search_player_observations(
    q: str = Query(..., min_length=2, max_length=100),
    sport: str | None = Query(default=None, min_length=2, max_length=80),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Search player observations already ingested; never fabricate missing stats."""
    term = q.strip()
    if len(term) < 2:
        raise HTTPException(status_code=422, detail="Enter at least two characters.")
    query = select(DataObservation).where(
        DataObservation.entity_type == "player",
        DataObservation.entity_name.ilike(f"%{term}%"),
    )
    if sport:
        query = query.where(DataObservation.sport == sport.strip().lower())
    rows = db.execute(
        query.order_by(DataObservation.observed_at.desc(), DataObservation.id.desc()).limit(1000)
    ).scalars().all()

    profiles = {}
    for row in rows:
        key = (row.sport, row.league or "", row.entity_id, row.entity_name or row.entity_id)
        profile = profiles.setdefault(key, {
            "sport": row.sport, "league": row.league, "player_id": row.entity_id,
            "player_name": row.entity_name or row.entity_id, "metrics": {}, "game_logs": {},
        })
        observed_at = as_utc(row.observed_at).isoformat()
        metric_value = {
            "metric": row.metric, "value_number": row.value_number,
            "value_text": row.value_text, "unit": row.unit,
            "source": row.source, "observed_at": observed_at,
            "event_key": row.event_key or None, "context": row.context or {},
        }
        context = row.context or {}
        if row.event_key and context.get("stat_scope") == "game":
            game = profile["game_logs"].setdefault(row.event_key, {
                "event_key": row.event_key,
                "game_date": context.get("game_date") or context.get("game_date_utc"),
                "opponent": context.get("opponent") or context.get("opponent_team"),
                "team": context.get("team") or context.get("team_name"),
                "metrics": {},
            })
            if row.metric not in game["metrics"]:
                game["metrics"][row.metric] = metric_value
        elif row.metric not in profile["metrics"]:
            profile["metrics"][row.metric] = metric_value
    results = []
    for profile in profiles.values():
        profile["metrics"] = sorted(profile["metrics"].values(), key=lambda item: item["metric"])
        profile["metric_count"] = len(profile["metrics"])
        profile["game_logs"] = sorted(
            [
                {**game, "metrics": sorted(game["metrics"].values(), key=lambda item: item["metric"])}
                for game in profile["game_logs"].values()
            ],
            key=lambda game: game.get("game_date") or game["event_key"],
            reverse=True,
        )
        all_observations = profile["metrics"] + [
            metric for game in profile["game_logs"] for metric in game["metrics"]
        ]
        profile["game_count"] = len(profile["game_logs"])
        profile["newest_observation_at"] = max(
            (item["observed_at"] for item in all_observations), default=None
        )
        results.append(profile)
    results.sort(key=lambda item: item["newest_observation_at"] or "", reverse=True)
    return {
        "query": term, "sport_filter": sport, "players_found": len(results[:limit]),
        "players": results[:limit],
        "data_note": "Only previously ingested player observations are shown. Missing metrics are not zero; source coverage and update times vary.",
    }


@app.get("/api/backtest/nfl-opportunity-scenarios")
def backtest_nfl_opportunity_scenarios(
    player_id: str = Query(min_length=1, max_length=120),
    metric: str = Query(min_length=1, max_length=100),
    db: Session = Depends(get_db),
):
    """Walk-forward comparison of a workload scenario vs a recency-weighted production baseline.

    Every prediction is made at the target game's kickoff using only prior games
    whose observations were available before that kickoff. This evaluates raw
    stat error, not betting ROI or calibrated probabilities.
    """
    normalized_metric = metric.strip().lower()
    opportunity_candidates = {
        "receiving_yards": ["targets"],
        "rushing_yards": ["carries", "rushing_attempts"],
        "passing_yards": ["passing_attempts"],
    }.get(normalized_metric)
    if opportunity_candidates is None:
        raise HTTPException(status_code=422, detail="Supported metrics: receiving_yards, rushing_yards, passing_yards.")

    rows = db.execute(
        select(DataObservation).where(
            DataObservation.sport == "nfl",
            DataObservation.entity_type == "player",
            DataObservation.entity_id == player_id,
            DataObservation.metric.in_([normalized_metric, *opportunity_candidates]),
            DataObservation.event_key.is_not(None),
            DataObservation.event_start_at.is_not(None),
            DataObservation.value_number.is_not(None),
            DataObservation.context["stat_scope"].as_string() == "game",
        ).order_by(DataObservation.event_start_at.asc(), DataObservation.observed_at.asc(), DataObservation.id.asc())
    ).scalars().all()

    # Keep the latest available record per event/metric for each target cutoff.
    targets_by_event = {}
    for row in rows:
        if row.metric == normalized_metric:
            key = row.event_key
            current = targets_by_event.get(key)
            if current is None or (as_utc(row.observed_at), row.id) > (as_utc(current.observed_at), current.id):
                targets_by_event[key] = row
    targets = sorted(targets_by_event.values(), key=lambda row: (as_utc(row.event_start_at), row.event_key))

    predictions = []
    skipped = {"insufficient_prior_games": 0, "insufficient_paired_opportunities": 0}
    for target in targets:
        cutoff = as_utc(target.event_start_at)
        prior_by_event_metric = {}
        for row in rows:
            event_start = as_utc(row.event_start_at)
            observed = as_utc(row.observed_at)
            if event_start >= cutoff or observed >= cutoff:
                continue
            key = (row.event_key, row.metric)
            current = prior_by_event_metric.get(key)
            if current is None or (observed, row.id) > (as_utc(current.observed_at), current.id):
                prior_by_event_metric[key] = row

        production_by_event = {
            event_key: row for (event_key, metric_name), row in prior_by_event_metric.items()
            if metric_name == normalized_metric
        }
        prior_games = sorted(
            production_by_event.values(),
            key=lambda row: (as_utc(row.event_start_at), row.event_key),
            reverse=True,
        )
        if len(prior_games) < 5:
            skipped["insufficient_prior_games"] += 1
            continue

        weighted_values = [
            (float(row.value_number), 0.85 ** index)
            for index, row in enumerate(prior_games)
        ]
        baseline_weight = sum(weight for _, weight in weighted_values)
        baseline_prediction = sum(value * weight for value, weight in weighted_values) / baseline_weight

        candidate_pairs = {}
        for candidate in opportunity_candidates:
            candidate_pairs[candidate] = [
                (row, float(row.value_number),
                 float(prior_by_event_metric[(row.event_key, candidate)].value_number), game_index)
                for game_index, row in enumerate(prior_games)
                if (row.event_key, candidate) in prior_by_event_metric
                and float(prior_by_event_metric[(row.event_key, candidate)].value_number) > 0
            ]
        opportunity_metric, paired = max(
            candidate_pairs.items(), key=lambda item: len(item[1])
        )
        if len(paired) < 8:
            skipped["insufficient_paired_opportunities"] += 1
            continue
        # Keep the true game age: missing workload rows must not make older
        # production/opportunity pairs look artificially recent.
        recent_paired = [item for item in paired if item[3] < 5]
        if len(recent_paired) < 3:
            skipped["insufficient_paired_opportunities"] += 1
            continue
        efficiency_weight_total = sum(
            (production / opportunity) * (0.85 ** game_index)
            for _, production, opportunity, game_index in paired
        )
        efficiency_weight = sum(0.85 ** game_index for _, _, _, game_index in paired)
        weighted_efficiency = efficiency_weight_total / efficiency_weight
        recent_opportunity_average = sum(opportunity for _, _, opportunity, _ in recent_paired) / len(recent_paired)
        scenario_prediction = weighted_efficiency * recent_opportunity_average
        actual = float(target.value_number)
        predictions.append({
            "event_key": target.event_key,
            "event_start_at": cutoff.isoformat(),
            "actual": round(actual, 3),
            "recency_weighted_baseline": round(baseline_prediction, 3),
            "opportunity_scenario": round(scenario_prediction, 3),
            "prior_production_games": len(prior_games),
            "prior_paired_games": len(paired),
            "recent_paired_games": len(recent_paired),
            "opportunity_metric": opportunity_metric,
            "feature_cutoff": cutoff.isoformat(),
        })

    def error_summary(key):
        errors = [item[key] - item["actual"] for item in predictions]
        if not errors:
            return {"mae": None, "rmse": None, "mean_error": None}
        return {
            "mae": round(sum(abs(error) for error in errors) / len(errors), 3),
            "rmse": round((sum(error * error for error in errors) / len(errors)) ** 0.5, 3),
            "mean_error": round(sum(errors) / len(errors), 3),
        }

    baseline_errors = error_summary("recency_weighted_baseline")
    opportunity_errors = error_summary("opportunity_scenario")
    baseline_mae = baseline_errors["mae"]
    opportunity_mae = opportunity_errors["mae"]
    mae_improvement_pct = (
        round((baseline_mae - opportunity_mae) / baseline_mae * 100, 2)
        if baseline_mae is not None and baseline_mae > 0 and opportunity_mae is not None
        else None
    )
    opportunity_lower_error_games = sum(
        abs(item["opportunity_scenario"] - item["actual"])
        < abs(item["recency_weighted_baseline"] - item["actual"])
        for item in predictions
    )
    return {
        "player_id": player_id,
        "sport": "nfl",
        "metric": normalized_metric,
        "opportunity_metric_options": opportunity_candidates,
        "evaluation_count": len(predictions),
        "baseline": baseline_errors,
        "opportunity_scenario": opportunity_errors,
        "comparison": {
            "mae_improvement_pct": mae_improvement_pct,
            "opportunity_lower_error_games": opportunity_lower_error_games,
            "baseline_lower_or_equal_error_games": len(predictions) - opportunity_lower_error_games,
            "interpretation": "Positive MAE improvement means the opportunity scenario had lower average absolute error; negative means it performed worse. This is descriptive and not a betting edge."
        },
        "skipped_targets": skipped,
        "predictions": predictions,
        "methodology": "Walk-forward by target kickoff. Each feature observation must have both an earlier event start and observed_at strictly before the target kickoff. The first eligible forecast requires at least five prior production games, eight paired opportunity games, and three recent paired games.",
        "warning": "Exploratory raw-stat error comparison only; this is not a betting ROI backtest. No historical sportsbook lines, odds, vig, opponent adjustment, injury adjustment, calibration, or profitability claim is included.",
    }


@app.get("/api/analysis/player-model-readiness")
def get_player_model_readiness(db: Session = Depends(get_db)):
    """Report observed player-stat coverage before enabling sport-specific models."""
    rows = db.execute(
        select(
            DataObservation.sport,
            DataObservation.league,
            DataObservation.metric,
            DataObservation.source,
            func.count(DataObservation.id).label("observation_count"),
            func.count(func.distinct(DataObservation.entity_id)).label("player_count"),
            func.count(func.distinct(DataObservation.event_key)).label("event_count"),
            func.count(func.distinct(case((
                and_(
                    DataObservation.context["stat_scope"].as_string() == "game",
                    DataObservation.event_key != "",
                    DataObservation.event_start_at.is_not(None),
                ),
                DataObservation.entity_id,
            ), else_=None))).label("game_level_player_count"),
            func.count(func.distinct(case((
                and_(
                    DataObservation.context["stat_scope"].as_string() == "game",
                    DataObservation.event_key != "",
                    DataObservation.event_start_at.is_not(None),
                ),
                DataObservation.event_key,
            ), else_=None))).label("game_level_event_count"),
            func.sum(case((
                and_(
                    DataObservation.context["stat_scope"].as_string() == "game",
                    DataObservation.event_key != "",
                    DataObservation.event_start_at.is_not(None),
                ),
                1,
            ), else_=0)).label("game_level_observation_count"),
            func.max(case((
                and_(
                    DataObservation.context["stat_scope"].as_string() == "game",
                    DataObservation.event_key != "",
                    DataObservation.event_start_at.is_not(None),
                ),
                DataObservation.event_start_at,
            ), else_=None)).label("latest_game_at"),
            func.max(DataObservation.observed_at).label("latest_observed_at"),
        )
        .where(
            DataObservation.entity_type == "player",
            DataObservation.value_number.is_not(None),
            DataObservation.metric != "",
        )
        .group_by(
            DataObservation.sport,
            DataObservation.league,
            DataObservation.metric,
            DataObservation.source,
        )
        .order_by(
            DataObservation.sport,
            DataObservation.league,
            DataObservation.metric,
            DataObservation.source,
        )
    ).all()

    coverage = [{
        "sport": row.sport,
        "league": row.league,
        "metric": row.metric,
        "source": row.source,
        "observation_count": int(row.observation_count or 0),
        "player_count": int(row.player_count or 0),
        "event_count": int(row.event_count or 0),
        "game_level_player_count": int(row.game_level_player_count or 0),
        "game_level_event_count": int(row.game_level_event_count or 0),
        "game_level_observation_count": int(row.game_level_observation_count or 0),
        "latest_game_at": as_utc(row.latest_game_at).isoformat() if row.latest_game_at else None,
        "latest_observed_at": as_utc(row.latest_observed_at).isoformat() if row.latest_observed_at else None,
    } for row in rows]
    by_sport = {}
    for item in coverage:
        summary = by_sport.setdefault(item["sport"], {
            "sport": item["sport"], "leagues": set(), "metrics": set(),
            "observations": 0,
        })
        summary["leagues"].add(item["league"])
        summary["metrics"].add(item["metric"])
        summary["observations"] += item["observation_count"]

    sports = [{
        "sport": sport,
        "leagues_with_player_data": len(summary["leagues"]),
        "distinct_metrics": sorted(summary["metrics"]),
        "observation_rows": summary["observations"],
        "coverage_groups": sum(1 for item in coverage if item["sport"] == sport),
    } for sport, summary in sorted(by_sport.items())]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sports_with_numeric_player_data": sports,
        "coverage": coverage,
        "model_readiness_note": "Coverage counts describe stored numeric player observations only. They do not prove complete seasons, game-log consistency, point-in-time safety, usable opportunity pairings, or predictive accuracy. A sport-specific model must pass its own data-quality and walk-forward validation gates before producing projections.",
        "sports_not_yet_observed": [sport for sport in ["nfl", "ncaab", "nhl", "mlb", "nba", "wnba", "soccer", "international_hockey", "international_basketball"] if sport not in by_sport],
    }


@app.get("/api/analysis/nfl-player-projections")
def get_nfl_player_projections(
    metric: str = Query(default="receiving_yards", min_length=1, max_length=100),
    limit: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Rank research-only NFL yardage scenarios from game-level production and usage."""
    normalized_metric = metric.strip().lower()
    opportunity_candidates = {
        "receiving_yards": ["targets"],
        "rushing_yards": ["carries", "rushing_attempts"],
        "passing_yards": ["attempts", "passing_attempts"],
    }.get(normalized_metric)
    if opportunity_candidates is None:
        raise HTTPException(
            status_code=422,
            detail="Supported metrics: receiving_yards, rushing_yards, and passing_yards.",
        )

    now_utc = datetime.now(timezone.utc)
    rows = db.execute(
        select(DataObservation).where(
            DataObservation.sport == "nfl",
            DataObservation.entity_type == "player",
            DataObservation.metric.in_([normalized_metric, *opportunity_candidates]),
            DataObservation.event_key.is_not(None),
            DataObservation.event_start_at.is_not(None),
            DataObservation.event_start_at < now_utc,
            DataObservation.observed_at < now_utc,
            DataObservation.value_number.is_not(None),
            DataObservation.context["stat_scope"].as_string() == "game",
        ).order_by(
            DataObservation.entity_id.asc(),
            DataObservation.event_start_at.desc(),
            DataObservation.observed_at.desc(),
            DataObservation.id.desc(),
        )
    ).scalars().all()

    # Retain the latest known value for each player's event and metric.
    latest = {}
    names = {}
    positions = {}
    for row in rows:
        player_id = str(row.entity_id)
        event_key = str(row.event_key)
        metric_key = row.metric
        key = (player_id, event_key, metric_key)
        if key in latest:
            continue
        latest[key] = (row, float(row.value_number))
        names[player_id] = row.entity_name or player_id
        position = (row.context or {}).get("position")
        if position:
            positions[player_id] = str(position).upper()

    player_ids = sorted({key[0] for key in latest})
    ranked = []
    excluded_insufficient_production = 0
    excluded_insufficient_usage = 0
    for player_id in player_ids:
        production_rows = [
            (row, value) for (pid, _, metric_key), (row, value) in latest.items()
            if pid == player_id and metric_key == normalized_metric
        ]
        production_rows.sort(key=lambda item: (as_utc(item[0].event_start_at), as_utc(item[0].observed_at)), reverse=True)
        if len(production_rows) < 8:
            excluded_insufficient_production += 1
            continue

        paired_options = []
        for opportunity_metric in opportunity_candidates:
            pairs = []
            for production_row, production in production_rows:
                opportunity = latest.get((player_id, str(production_row.event_key), opportunity_metric))
                if opportunity is not None and opportunity[1] > 0 and production >= 0:
                    pairs.append((production_row, production, opportunity[1]))
            paired_options.append((opportunity_metric, pairs))
        opportunity_metric, pairs = max(paired_options, key=lambda item: len(item[1]))
        if len(pairs) < 8:
            excluded_insufficient_usage += 1
            continue

        recent_pairs = pairs[:5]
        if len(recent_pairs) < 3:
            excluded_insufficient_usage += 1
            continue
        previous_pairs = pairs[5:10]
        recent_usage = sum(opportunity for _, _, opportunity in recent_pairs) / len(recent_pairs)
        previous_usage = (
            sum(opportunity for _, _, opportunity in previous_pairs) / len(previous_pairs)
            if previous_pairs else None
        )
        usage_change_pct = (
            round((recent_usage - previous_usage) / previous_usage * 100, 1)
            if previous_usage is not None and previous_usage > 0 else None
        )
        efficiency_values = [production / opportunity for _, production, opportunity in pairs]
        efficiency_mean = sum(efficiency_values) / len(efficiency_values)
        efficiency_stddev = (
            sum((value - efficiency_mean) ** 2 for value in efficiency_values) / len(efficiency_values)
        ) ** 0.5
        efficiency_cv_pct = (
            round(efficiency_stddev / efficiency_mean * 100, 1)
            if efficiency_mean > 0 else None
        )
        recent_productions = [production for _, production, _ in recent_pairs]
        recent_production_per_game = sum(recent_productions) / len(recent_productions)
        production_mean = sum(production for _, production, _ in pairs) / len(pairs)
        production_stddev = (
            sum((production - production_mean) ** 2 for _, production, _ in pairs) / len(pairs)
        ) ** 0.5
        production_cv_pct = (
            round(production_stddev / production_mean * 100, 1)
            if production_mean > 0 else None
        )
        # Preserve each pair's true age while avoiding a repeated
        # linear scan through the production history for every observation.
        production_age_by_event = {
            row.event_key: index
            for index, (row, _) in enumerate(production_rows)
        }
        pair_weights = [
            0.85 ** production_age_by_event[row.event_key]
            for row, _, _ in pairs
        ]
        weight_total = sum(pair_weights)
        efficiency = sum(
            (production / opportunity) * weight
            for (_, production, opportunity), weight in zip(pairs, pair_weights)
        ) / weight_total
        estimate = efficiency * recent_usage
        ranked.append({
            "player_id": player_id,
            "player_name": names.get(player_id, player_id),
            "position": positions.get(player_id),
            "metric": normalized_metric,
            "opportunity_metric": opportunity_metric,
            "estimated_value": round(estimate, 2),
            "recency_weighted_efficiency_per_opportunity": round(efficiency, 4),
            "recent_opportunities_per_game": round(recent_usage, 2),
            "recent_production_per_game": round(recent_production_per_game, 2),
            "usage_change_pct_vs_previous_five": usage_change_pct,
            "efficiency_stddev_per_opportunity": round(efficiency_stddev, 4),
            "efficiency_cv_pct": efficiency_cv_pct,
            "production_stddev_per_game": round(production_stddev, 2),
            "production_cv_pct": production_cv_pct,
            "production_games": len(production_rows),
            "paired_games": len(pairs),
            "recent_paired_games": len(recent_pairs),
            "latest_game_at": as_utc(production_rows[0][0].event_start_at).isoformat(),
            "method": "Recency-weighted production per opportunity multiplied by average opportunity volume in the latest five paired games.",
        })

    ranked.sort(key=lambda item: (-item["estimated_value"], item["player_name"].lower()))
    for index, item in enumerate(ranked[:limit], start=1):
        item["rank"] = index
    return {
        "sport": "nfl",
        "metric": normalized_metric,
        "generated_at": now_utc.isoformat(),
        "players_ranked": len(ranked[:limit]),
        "eligible_players_before_limit": len(ranked),
        "excluded_insufficient_production": excluded_insufficient_production,
        "excluded_insufficient_usage": excluded_insufficient_usage,
        "minimum_production_games": 8,
        "minimum_paired_usage_games": 8,
        "recent_usage_window": 5,
        "players": ranked[:limit],
        "model_status": "research_only_not_betting_recommendations",
        "warning": "These are opportunity-based yardage scenarios, not calibrated forecasts or betting probabilities. Rankings depend on ingested game-log coverage and do not adjust for upcoming opponent, injuries, weather, pace, role changes, or sportsbook prices. No betting edge or profitability is implied.",
    }


@app.get("/api/backtest/nfl-red-zone-td-signal")
def backtest_nfl_red_zone_td_signal(
    prior_games: int = Query(default=5, ge=3, le=10),
    opportunity_threshold: float = Query(default=1.0, ge=0, le=10),
    db: Session = Depends(get_db),
):
    """Walk-forward diagnostic: prior red-zone usage vs next-game TD outcomes; not betting ROI."""
    now_utc = datetime.now(timezone.utc)
    metrics = (
        "rushing_tds", "receiving_tds", "red_zone_targets",
        "red_zone_carries", "inside_5_targets", "inside_5_carries",
    )
    rows = db.execute(
        select(DataObservation).where(
            DataObservation.sport == "nfl",
            DataObservation.entity_type == "player",
            DataObservation.metric.in_(metrics),
            DataObservation.event_key.is_not(None),
            DataObservation.event_start_at.is_not(None),
            DataObservation.event_start_at < now_utc,
            DataObservation.observed_at < now_utc,
            DataObservation.value_number.is_not(None),
            DataObservation.context["stat_scope"].as_string() == "game",
        ).order_by(
            DataObservation.entity_id.asc(),
            DataObservation.event_start_at.asc(),
            DataObservation.observed_at.asc(),
            DataObservation.id.asc(),
        )
    ).scalars().all()

    by_player = {}
    latest = {}
    for row in rows:
        player_id = str(row.entity_id)
        event_key = str(row.event_key)
        key = (player_id, event_key, row.metric)
        if key not in latest or as_utc(row.observed_at) >= as_utc(latest[key].observed_at):
            latest[key] = row
    for (player_id, event_key, metric), row in latest.items():
        value = float(row.value_number)
        if not math.isfinite(value) or value < 0:
            continue
        game = by_player.setdefault(player_id, {}).setdefault(
            event_key, {
                "event_start_at": row.event_start_at,
                "rushing_tds": None, "receiving_tds": None,
                "red_zone_targets": 0.0, "red_zone_carries": 0.0,
                "has_opportunity_record": False,
            }
        )
        game[metric] = value
        if metric.startswith("red_zone_") or metric.startswith("inside_5_"):
            game["has_opportunity_record"] = True
        if as_utc(row.event_start_at) < as_utc(game["event_start_at"]):
            game["event_start_at"] = row.event_start_at

    high_usage = []
    low_usage = []
    prediction_rows = 0
    players_evaluated = 0
    for player_id, games_by_event in by_player.items():
        games = sorted(
            games_by_event.values(),
            key=lambda game: as_utc(game["event_start_at"]),
        )
        evaluated_player = False
        for index in range(prior_games, len(games)):
            target = games[index]
            if target["rushing_tds"] is None and target["receiving_tds"] is None:
                continue
            history = [
                game for game in games[:index]
                if game["has_opportunity_record"]
            ][-prior_games:]
            if len(history) < prior_games:
                continue
            prior_red_zone_per_game = sum(
                game["red_zone_targets"] + game["red_zone_carries"]
                for game in history
            ) / prior_games
            target_scored = int(
                (target["rushing_tds"] or 0) + (target["receiving_tds"] or 0) > 0
            )
            record = {
                "player_id": player_id,
                "target_game_at": as_utc(target["event_start_at"]).isoformat(),
                "prior_red_zone_opportunities_per_game": round(prior_red_zone_per_game, 3),
                "target_game_scored": target_scored,
            }
            prediction_rows += 1
            evaluated_player = True
            (high_usage if prior_red_zone_per_game >= opportunity_threshold else low_usage).append(record)
        if evaluated_player:
            players_evaluated += 1

    def summarize(bucket):
        count = len(bucket)
        return {
            "samples": count,
            "games_with_td": sum(row["target_game_scored"] for row in bucket),
            "next_game_td_rate_pct": round(
                sum(row["target_game_scored"] for row in bucket) / count * 100, 1
            ) if count else None,
            "average_prior_red_zone_opportunities_per_game": round(
                sum(row["prior_red_zone_opportunities_per_game"] for row in bucket) / count, 3
            ) if count else None,
        }

    high_summary = summarize(high_usage)
    low_summary = summarize(low_usage)
    difference = None
    if high_summary["next_game_td_rate_pct"] is not None and low_summary["next_game_td_rate_pct"] is not None:
        difference = round(
            high_summary["next_game_td_rate_pct"] - low_summary["next_game_td_rate_pct"], 1
        )
    return {
        "sport": "nfl",
        "method": "walk_forward_prior_game_opportunity_buckets",
        "prior_games": prior_games,
        "opportunity_threshold_per_game": opportunity_threshold,
        "players_evaluated": players_evaluated,
        "prediction_rows": prediction_rows,
        "high_prior_usage": high_summary,
        "low_prior_usage": low_summary,
        "high_minus_low_td_rate_percentage_points": difference,
        "model_status": "historical_signal_diagnostic_only",
        "warning": "This is a descriptive walk-forward association, not a calibrated touchdown probability or betting backtest. Only games with observed play-by-play opportunity records enter the prior window; coverage and player-role changes can bias the sample. No odds, vig, ROI, confidence intervals, or causal effect are modeled.",
    }


@app.get("/api/analysis/nfl-touchdown-research")
def get_nfl_touchdown_research(
    limit: int = Query(default=100, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Rank historical rushing/receiving TD production; deliberately not a probability model."""
    now_utc = datetime.now(timezone.utc)
    rows = db.execute(
        select(DataObservation).where(
            DataObservation.sport == "nfl",
            DataObservation.entity_type == "player",
            DataObservation.metric.in_(["rushing_tds", "receiving_tds"]),
            DataObservation.event_key.is_not(None),
            DataObservation.event_start_at.is_not(None),
            DataObservation.event_start_at < now_utc,
            DataObservation.observed_at < now_utc,
            DataObservation.value_number.is_not(None),
            DataObservation.context["stat_scope"].as_string() == "game",
        ).order_by(
            DataObservation.entity_id.asc(),
            DataObservation.event_start_at.desc(),
            DataObservation.observed_at.desc(),
            DataObservation.id.desc(),
        )
    ).scalars().all()

    latest = {}
    names = {}
    positions = {}
    for row in rows:
        player_id = str(row.entity_id)
        event_key = str(row.event_key)
        key = (player_id, event_key, row.metric)
        if key in latest:
            continue
        value = float(row.value_number)
        if not math.isfinite(value) or value < 0:
            continue
        latest[key] = (row, value)
        names[player_id] = row.entity_name or player_id
        position = (row.context or {}).get("position")
        if position:
            positions[player_id] = str(position).upper()

    by_player = {}
    for (player_id, event_key, metric), (row, value) in latest.items():
        game = by_player.setdefault(player_id, {}).setdefault(
            event_key, {"row": row, "rushing_tds": 0.0, "receiving_tds": 0.0}
        )
        game[metric] = value
        if as_utc(row.event_start_at) > as_utc(game["row"].event_start_at):
            game["row"] = row

    ranked = []
    excluded_insufficient_games = 0
    for player_id, games_by_event in by_player.items():
        games = sorted(
            games_by_event.values(),
            key=lambda item: (as_utc(item["row"].event_start_at), as_utc(item["row"].observed_at)),
            reverse=True,
        )
        if len(games) < 8:
            excluded_insufficient_games += 1
            continue
        rushing_totals = [game["rushing_tds"] for game in games]
        receiving_totals = [game["receiving_tds"] for game in games]
        totals = [rushing + receiving for rushing, receiving in zip(rushing_totals, receiving_totals)]
        weights = [0.85 ** index for index in range(len(totals))]
        weight_sum = sum(weights)
        weighted_td_per_game = sum(value * weight for value, weight in zip(totals, weights)) / weight_sum
        scored_games = sum(value > 0 for value in totals)
        recent = totals[:5]
        recent_ten = totals[:10]
        ranked.append({
            "player_id": player_id,
            "player_name": names.get(player_id, player_id),
            "position": positions.get(player_id),
            "games_sampled": len(games),
            "total_rushing_tds": round(sum(rushing_totals), 2),
            "total_receiving_tds": round(sum(receiving_totals), 2),
            "total_rushing_receiving_tds": round(sum(totals), 2),
            "td_per_game": round(sum(totals) / len(totals), 3),
            "recency_weighted_td_per_game": round(weighted_td_per_game, 3),
            "games_with_td": scored_games,
            "historical_td_scoring_rate_pct": round(scored_games / len(games) * 100, 1),
            "last_five_tds": round(sum(recent), 2),
            "last_five_games_with_td": sum(value > 0 for value in recent),
            "last_five_scoring_rate_pct": round(sum(value > 0 for value in recent) / len(recent) * 100, 1),
            "last_ten_games_with_td": sum(value > 0 for value in recent_ten),
            "last_ten_scoring_rate_pct": round(sum(value > 0 for value in recent_ten) / len(recent_ten) * 100, 1),
            "latest_game_at": as_utc(games[0]["row"].event_start_at).isoformat(),
        })

    opportunity_metrics = (
        "red_zone_targets", "red_zone_carries", "inside_5_targets",
        "inside_5_carries", "goal_to_go_targets", "goal_to_go_carries",
    )
    opportunity_by_player = {}
    ranked_ids = [item["player_id"] for item in ranked]
    if ranked_ids:
        opportunity_rows = db.execute(
            select(DataObservation).where(
                DataObservation.sport == "nfl",
                DataObservation.entity_type == "player",
                DataObservation.entity_id.in_(ranked_ids),
                DataObservation.metric.in_(opportunity_metrics),
                DataObservation.event_key.is_not(None),
                DataObservation.event_start_at.is_not(None),
                DataObservation.event_start_at < now_utc,
                DataObservation.observed_at < now_utc,
                DataObservation.value_number.is_not(None),
                DataObservation.context["stat_scope"].as_string() == "game",
            ).order_by(
                DataObservation.entity_id.asc(),
                DataObservation.event_start_at.desc(),
                DataObservation.observed_at.desc(),
                DataObservation.id.desc(),
            )
        ).scalars().all()
        latest_opportunities = {}
        for row in opportunity_rows:
            key = (str(row.entity_id), str(row.event_key), row.metric)
            if key in latest_opportunities:
                continue
            value = float(row.value_number)
            if not math.isfinite(value) or value < 0:
                continue
            latest_opportunities[key] = row
        for (player_id, event_key, metric), row in latest_opportunities.items():
            game = opportunity_by_player.setdefault(player_id, {}).setdefault(
                event_key, {"event_start_at": row.event_start_at, **{name: 0.0 for name in opportunity_metrics}}
            )
            game[metric] = float(row.value_number)
            if as_utc(row.event_start_at) > as_utc(game["event_start_at"]):
                game["event_start_at"] = row.event_start_at
    for item in ranked:
        opportunity_games = sorted(
            opportunity_by_player.get(item["player_id"], {}).values(),
            key=lambda game: as_utc(game["event_start_at"]),
            reverse=True,
        )
        item["opportunity_games_sampled"] = len(opportunity_games)
        for metric in opportunity_metrics:
            item[f"season_{metric}"] = round(sum(game[metric] for game in opportunity_games), 2)
            item[f"last_five_{metric}"] = round(sum(game[metric] for game in opportunity_games[:5]), 2)
            item[f"last_ten_{metric}"] = round(sum(game[metric] for game in opportunity_games[:10]), 2)
    rank_key = lambda item: (-item["recency_weighted_td_per_game"], -item["historical_td_scoring_rate_pct"], item["player_name"].lower())
    ranked.sort(key=rank_key)
    position_ranks = {}
    for item in ranked:
        position = item.get("position") or "UNK"
        position_ranks.setdefault(position, []).append(item)
    for index, item in enumerate(ranked, start=1):
        item["rank"] = index
    for position_players in position_ranks.values():
        for index, item in enumerate(sorted(position_players, key=rank_key), start=1):
            item["position_rank"] = index
    return {
        "sport": "nfl",
        "generated_at": now_utc.isoformat(),
        "players_ranked": len(ranked[:limit]),
        "eligible_players_before_limit": len(ranked),
        "position_counts": {position: len(players) for position, players in position_ranks.items()},
        "excluded_insufficient_games": excluded_insufficient_games,
        "minimum_games": 8,
        "players": ranked[:limit],
        "model_status": "historical_touchdown_research_only",
        "warning": "This board summarizes historical rushing and receiving touchdowns and separately reports observed red-zone and goal-line opportunities when available. Opportunity sample sizes can be incomplete until the new play-by-play feed is refreshed. Historical scoring frequency is not an anytime-touchdown probability and has not been calibrated or validated for betting.",
    }


@app.get("/api/data/players/{player_id}/prop-baseline")
def get_player_prop_baseline(
    player_id: str = Path(min_length=1, max_length=120),
    sport: str = Query(min_length=2, max_length=80),
    metric: str = Query(min_length=1, max_length=100),
    line: float | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    as_of: datetime | None = Query(default=None, description="Optional timezone-aware cutoff for a point-in-time historical view."),
    opponent_team_id: str | None = Query(default=None, min_length=1, max_length=80, description="Optional upcoming NFL opponent team ID for matchup research."),
    db: Session = Depends(get_db),
):
    """Summarize observed game logs; optional as_of creates a conservative point-in-time view."""
    as_of_utc = None
    if as_of is not None:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise HTTPException(status_code=422, detail="as_of must include a timezone offset, such as Z or +00:00.")
        as_of_utc = as_utc(as_of)
    # Deduplicate in the database before building the game sample. Applying a
    # raw-row LIMIT first can let duplicate provider snapshots crowd out older
    # unique games; removing the cap entirely can make this endpoint unbounded.
    latest_game_observations = select(
        DataObservation.id.label("observation_id"),
        func.row_number().over(
            partition_by=DataObservation.event_key,
            order_by=(DataObservation.observed_at.desc(), DataObservation.id.desc()),
        ).label("row_number"),
    ).where(
        DataObservation.entity_type == "player",
        DataObservation.entity_id == player_id,
        DataObservation.sport == sport.strip().lower(),
        DataObservation.metric == metric.strip().lower(),
        DataObservation.event_key.is_not(None),
        DataObservation.value_number.is_not(None),
        DataObservation.context["stat_scope"].as_string() == "game",
        *([DataObservation.event_start_at.is_not(None), DataObservation.event_start_at < as_of_utc,
           DataObservation.observed_at <= as_of_utc] if as_of_utc is not None else []),
    ).subquery()
    rows = db.execute(
        select(DataObservation)
        .join(latest_game_observations, DataObservation.id == latest_game_observations.c.observation_id)
        .where(latest_game_observations.c.row_number == 1)
        .order_by(DataObservation.observed_at.desc(), DataObservation.id.desc())
    ).scalars().all()
    by_event = {row.event_key: row for row in rows}
    def game_sort_timestamp(row):
        # Prefer the event's actual start, then the provider's game-date context.
        # observed_at is only a fallback because feeds can backfill old games later.
        if row.event_start_at is not None:
            return as_utc(row.event_start_at).timestamp()
        context = row.context or {}
        raw_game_date = context.get("game_date") or context.get("game_date_utc")
        if raw_game_date:
            try:
                parsed = datetime.fromisoformat(str(raw_game_date).replace("Z", "+00:00"))
                return as_utc(parsed).timestamp()
            except ValueError:
                try:
                    return datetime.combine(date.fromisoformat(str(raw_game_date)), datetime.min.time(), tzinfo=timezone.utc).timestamp()
                except ValueError:
                    pass
        return as_utc(row.observed_at).timestamp()

    games = sorted(by_event.values(), key=lambda row: (game_sort_timestamp(row), row.id), reverse=True)[:limit]
    values = [float(row.value_number) for row in games]

    # Workload is a separate context signal: minutes for college basketball,
    # usage/snap volume for football, and time-on-ice/shift volume for hockey.
    workload_candidates = {
        "ncaab": ["min", "minutes"],
        "nfl": ["snap_pct", "offense_snaps", "targets", "carries", "rushing_attempts", "passing_attempts"],
        "nhl": ["toi", "timeonice", "time_on_ice", "shifts"],
    }.get(sport.strip().lower(), [])
    workload = None
    workload_by_metric = {}
    event_keys = [row.event_key for row in games if row.event_key]
    if workload_candidates and event_keys:
        workload_rows = db.execute(
            select(DataObservation).where(
                DataObservation.entity_type == "player",
                DataObservation.entity_id == player_id,
                DataObservation.sport == sport.strip().lower(),
                DataObservation.event_key.in_(event_keys),
                DataObservation.metric.in_(workload_candidates),
                *([DataObservation.observed_at <= as_of_utc] if as_of_utc is not None else []),
            ).order_by(DataObservation.observed_at.desc(), DataObservation.id.desc())
        ).scalars().all()
        workload_by_metric = {}
        for workload_row in workload_rows:
            if workload_row.value_number is None or (workload_row.context or {}).get("stat_scope") != "game":
                continue
            workload_by_metric.setdefault(workload_row.metric, {}).setdefault(
                workload_row.event_key, float(workload_row.value_number)
            )
        workload_signals = {}
        recent_game_window = games[:5]
        previous_game_window = games[5:10]
        minimum_comparison_games = 3

        def workload_window_values(metric_name, game_window):
            metric_values = workload_by_metric.get(metric_name, {})
            return [
                metric_values[row.event_key]
                for row in game_window
                if row.event_key in metric_values
            ]

        for metric_name in workload_candidates:
            metric_values = workload_by_metric.get(metric_name, {})
            if not metric_values:
                continue
            recent_values = workload_window_values(metric_name, recent_game_window)
            previous_values = workload_window_values(metric_name, previous_game_window)
            recent_average = sum(recent_values) / len(recent_values) if recent_values else None
            previous_average = sum(previous_values) / len(previous_values) if previous_values else None
            comparison_ready = (
                len(recent_values) >= minimum_comparison_games
                and len(previous_values) >= minimum_comparison_games
            )
            difference = recent_average - previous_average if comparison_ready else None
            workload_signals[metric_name] = {
                "games_with_data": len(metric_values),
                "recent_window_games_with_data": len(recent_values),
                "previous_window_games_with_data": len(previous_values),
                "last_5_average": round(recent_average, 3) if recent_average is not None else None,
                "previous_5_average": round(previous_average, 3) if previous_average is not None else None,
                "difference": round(difference, 3) if difference is not None else None,
                "direction": "up" if difference is not None and difference > 0
                    else "down" if difference is not None and difference < 0
                    else "flat" if difference is not None else None,
                "comparison_ready": comparison_ready,
                "minimum_comparison_games_per_window": minimum_comparison_games,
                "note": "Averages use the actual most-recent and preceding five-game windows; trend is withheld unless each window has at least three observations. Historical workload only, not a projection.",
            }
        available_workload = [
            metric_name for metric_name in workload_candidates
            if workload_by_metric.get(metric_name)
        ]
        if available_workload:
            workload_metric = max(
                available_workload,
                key=lambda metric_name: len(workload_by_metric[metric_name]),
            )
            recent_workload = workload_window_values(workload_metric, recent_game_window)
            previous_workload = workload_window_values(workload_metric, previous_game_window)
            recent_workload_average = sum(recent_workload) / len(recent_workload) if recent_workload else None
            previous_workload_average = sum(previous_workload) / len(previous_workload) if previous_workload else None
            comparison_ready = (
                len(recent_workload) >= minimum_comparison_games
                and len(previous_workload) >= minimum_comparison_games
            )
            difference = recent_workload_average - previous_workload_average if comparison_ready else None
            workload = {
                "metric": workload_metric,
                "games_with_data": len(workload_by_metric[workload_metric]),
                "recent_window_games_with_data": len(recent_workload),
                "previous_window_games_with_data": len(previous_workload),
                "last_5_average": round(recent_workload_average, 3) if recent_workload_average is not None else None,
                "previous_5_average": round(previous_workload_average, 3) if previous_workload_average is not None else None,
                "difference": round(difference, 3) if difference is not None else None,
                "direction": "up" if difference is not None and difference > 0
                    else "down" if difference is not None and difference < 0
                    else "flat" if difference is not None else None,
                "comparison_ready": comparison_ready,
                "minimum_comparison_games_per_window": minimum_comparison_games,
                "note": "Workload is descriptive context, not a projection. Trend requires at least three observations in each actual five-game window; coverage depends on sport and source.",
            }


    # Pair production with the matching opportunity from the same games.
    # This narrow scenario is transparent research context, not a forecast.
    opportunity_scenario = None
    nfl_opportunity_metrics = {
        "receiving_yards": ["targets"],
        "rushing_yards": ["carries", "rushing_attempts"],
        "passing_yards": ["passing_attempts"],
    }
    normalized_sport = sport.strip().lower()
    normalized_metric = metric.strip().lower()
    if normalized_sport == "nfl" and normalized_metric in nfl_opportunity_metrics and workload_by_metric:
        # Prefer the opportunity feed with the broadest valid game coverage.
        # A partially populated preferred alias must not hide a better fallback.
        opportunity_options = []
        for candidate in nfl_opportunity_metrics[normalized_metric]:
            candidate_values = workload_by_metric.get(candidate, {})
            candidate_pairs = [
                (row, float(row.value_number), candidate_values[row.event_key])
                for row in games
                if row.event_key in candidate_values
                and row.value_number is not None
                and candidate_values[row.event_key] > 0
            ]
            if candidate_pairs:
                opportunity_options.append((candidate, candidate_pairs))
        opportunity_metric, paired_games = (
            max(opportunity_options, key=lambda option: len(option[1]))
            if opportunity_options else (None, [])
        )
        if opportunity_metric:
            if len(paired_games) >= 8:
                game_recency_index = {
                    row.event_key: index for index, row in enumerate(games)
                }
                efficiency_weights = [
                    0.85 ** game_recency_index[row.event_key]
                    for row, _, _ in paired_games
                ]
                weighted_efficiency_total = sum(
                    (production / opportunities) * weight
                    for (_, production, opportunities), weight in zip(paired_games, efficiency_weights)
                    if opportunities > 0
                )
                positive_efficiency_weight = sum(
                    weight for (_, _, opportunities), weight in zip(paired_games, efficiency_weights)
                    if opportunities > 0
                )
                recent_event_keys = {game.event_key for game in recent_game_window}
                recent_paired = [
                    (production, opportunities)
                    for row, production, opportunities in paired_games
                    if row.event_key in recent_event_keys and opportunities > 0
                ]
                if positive_efficiency_weight > 0 and len(recent_paired) >= 3:
                    efficiency_per_opportunity = weighted_efficiency_total / positive_efficiency_weight
                    recent_opportunity_average = sum(value for _, value in recent_paired) / len(recent_paired)
                    opportunity_scenario = {
                        "production_metric": normalized_metric,
                        "opportunity_metric": opportunity_metric,
                        "paired_games": len(paired_games),
                        "recent_window_paired_games": len(recent_paired),
                        "recency_weighted_production_per_opportunity": round(efficiency_per_opportunity, 4),
                        "recent_opportunities_per_game": round(recent_opportunity_average, 3),
                        "scenario_value": round(efficiency_per_opportunity * recent_opportunity_average, 3),
                        "recency_decay": 0.85,
                        "minimum_paired_games": 8,
                        "minimum_recent_window_games": 3,
                        "note": "Historical scenario: recency-weighted production per opportunity multiplied by recent opportunity volume. Uses paired game observations only; not a calibrated projection or probability and does not adjust for opponent, injuries, pace, or market.",
                    }

    def summarize(sample):
        if not sample:
            return {"games": 0, "average": None, "median": None, "minimum": None, "maximum": None,
                    "hit_rate_over": None, "hit_rate_under": None, "push_rate": None}
        ordered = sorted(sample)
        middle = len(ordered) // 2
        median = ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
        over = sum(value > line for value in sample) if line is not None else None
        under = sum(value < line for value in sample) if line is not None else None
        pushes = sum(value == line for value in sample) if line is not None else None
        return {
            "games": len(sample), "average": round(sum(sample) / len(sample), 3),
            "median": round(median, 3), "minimum": min(sample), "maximum": max(sample),
            "hit_rate_over": round(over / len(sample) * 100, 1) if line is not None else None,
            "hit_rate_under": round(under / len(sample) * 100, 1) if line is not None else None,
            "push_rate": round(pushes / len(sample) * 100, 1) if line is not None else None,
        }
    availability_metrics = {
        "injury_status", "practice_status", "injury_type", "body_part",
        "depth_chart_position", "roster_status",
    }
    availability_rows = db.execute(
        select(DataObservation).where(
            DataObservation.entity_type == "player",
            DataObservation.entity_id == player_id,
            DataObservation.sport == sport.strip().lower(),
            DataObservation.metric.in_(availability_metrics),
            *([DataObservation.observed_at <= as_of_utc] if as_of_utc is not None else []),
        ).order_by(DataObservation.observed_at.desc(), DataObservation.id.desc())
    ).scalars().all()
    player_availability = {}
    for availability_row in availability_rows:
        if availability_row.metric in player_availability:
            continue
        player_availability[availability_row.metric] = {
            "value": availability_row.value_text if availability_row.value_text is not None else availability_row.value_number,
            "observed_at": as_utc(availability_row.observed_at).isoformat(),
            "source": availability_row.source,
        }

    opponent_groups = {}
    for row in games:
        context = row.context or {}
        opponent_id = context.get("opponent_team_id")
        opponent_name = context.get("opponent_team") or opponent_id
        if not opponent_id and not opponent_name:
            continue
        split_key = (str(opponent_id or opponent_name), str(context.get("home_away") or "unknown"))
        group = opponent_groups.setdefault(split_key, {
            "opponent_team_id": str(opponent_id) if opponent_id is not None else None,
            "opponent_team": str(opponent_name) if opponent_name is not None else "Unknown opponent",
            "home_away": str(context.get("home_away") or "unknown"),
            "values": [],
        })
        group["values"].append(float(row.value_number))
    opponent_splits = []
    for group in opponent_groups.values():
        opponent_splits.append({
            "opponent_team_id": group["opponent_team_id"],
            "opponent_team": group["opponent_team"],
            "home_away": group["home_away"],
            **summarize(group["values"]),
        })
    opponent_splits.sort(key=lambda item: (-item["games"], item["opponent_team"].lower()))

    # NFL opponent defense context is derived by reversing each opponent's
    # own offensive team-game totals. Team aggregates cannot identify position.
    opponent_defense = []
    if sport.strip().lower() == "nfl":
        opponent_ids = {
            str((row.context or {}).get("opponent_team_id"))
            for row in games if (row.context or {}).get("opponent_team_id")
        }
        requested_opponent_id = opponent_team_id.strip() if opponent_team_id else None
        if requested_opponent_id:
            opponent_ids.add(requested_opponent_id)
        allowed_metrics = {
            "passing_yards", "passing_tds", "passing_attempts", "completions",
            "rushing_yards", "rushing_tds", "rushing_attempts",
            "receiving_yards", "receiving_tds", "receptions",
            "total_yards", "points", "sacks_suffered", "interceptions",
            "fumbles_lost", "turnovers",
        }
        if opponent_ids:
            team_rows = db.execute(
                select(DataObservation).where(
                    DataObservation.sport == "nfl",
                    DataObservation.entity_type == "team",
                    DataObservation.source == "nflverse",
                    DataObservation.metric.in_(allowed_metrics),
                    DataObservation.context["stat_scope"].as_string() == "game",
                    DataObservation.context["opponent_team_id"].as_string().in_(opponent_ids),
                    DataObservation.event_key.is_not(None),
                    *([DataObservation.event_start_at.is_not(None), DataObservation.event_start_at < as_of_utc,
                       DataObservation.observed_at <= as_of_utc] if as_of_utc is not None else []),
                ).order_by(DataObservation.observed_at.desc(), DataObservation.id.desc()).limit(12000)
            ).scalars().all()
            defense_values = {}
            defense_names = {}
            defense_games = {}
            # Use the target player's actual game keys; team-stat rows may be missing
            # for a game and must not gate position-group defensive coverage.
            opponent_game_keys = {str(row.event_key) for row in games if row.event_key}
            for team_row in team_rows:
                context = team_row.context or {}
                defense_id = str(context.get("opponent_team_id") or "")
                game_key = str(team_row.event_key or "")
                if defense_id not in opponent_ids or not game_key or team_row.value_number is None:
                    continue
                metric_key = team_row.metric
                defense_values.setdefault(defense_id, {}).setdefault(metric_key, {}).setdefault(
                    game_key, float(team_row.value_number)
                )
                defense_names[defense_id] = context.get("opponent_team") or defense_id
                defense_games.setdefault(defense_id, set()).add(game_key)
            for defense_id in sorted(opponent_ids):
                metric_summaries = {}
                for metric_key, by_game in defense_values.get(defense_id, {}).items():
                    # nflverse game IDs encode zero-padded season/week; use game order, not ingest order.
                    sample = [value for _, value in sorted(by_game.items(), key=lambda item: item[0], reverse=True)]
                    metric_summaries[metric_key] = {
                        "games": len(sample),
                        "average_allowed": round(sum(sample) / len(sample), 2) if sample else None,
                        "last_5_average": round(sum(sample[:5]) / len(sample[:5]), 2) if sample else None,
                    }
                opponent_defense.append({
                    "team_id": defense_id,
                    "team": defense_names.get(defense_id, defense_id),
                    "games_sampled": len(defense_games.get(defense_id, set())),
                    "offensive_production_allowed": metric_summaries,
                    "note": "Team-level opponent production allowed. Not position-specific and not adjusted for pace, opponent quality, or game state.",
                })

    # Position-group defensive splits from actual opponent player game logs.
    # Sum player production by position and game; retain player/game keys to avoid
    # double-counting duplicate feed rows. These are descriptive, not adjusted rates.
    opponent_position_defense = []
    if sport.strip().lower() == "nfl" and opponent_ids:
        position_metrics = {
            "QB": {"passing_yards", "passing_tds", "passing_attempts", "completions", "interceptions", "rushing_yards", "rushing_tds"},
            "RB": {"rushing_yards", "rushing_tds", "rushing_attempts", "receptions", "receiving_yards", "receiving_tds", "targets"},
            "WR": {"receptions", "receiving_yards", "receiving_tds", "targets"},
            "TE": {"receptions", "receiving_yards", "receiving_tds", "targets"},
        }
        # Deduplicate provider snapshots in SQL before applying the safety cap.
        # Otherwise a busy feed can let repeated rows from a few games crowd
        # older unique games out of the position-defense sample.
        latest_position_observations = select(
            DataObservation.id.label("observation_id"),
            func.row_number().over(
                partition_by=(
                    DataObservation.event_key,
                    DataObservation.context["opponent_team_id"].as_string(),
                    DataObservation.context["position"].as_string(),
                    DataObservation.metric,
                    DataObservation.entity_id,
                ),
                order_by=(DataObservation.observed_at.desc(), DataObservation.id.desc()),
            ).label("row_number"),
        ).where(
            DataObservation.sport == "nfl",
            DataObservation.entity_type == "player",
            DataObservation.source == "nflverse",
            DataObservation.metric.in_(set().union(*position_metrics.values())),
            DataObservation.context["stat_scope"].as_string() == "game",
            DataObservation.context["opponent_team_id"].as_string().in_(opponent_ids),
            DataObservation.event_key.is_not(None),
            DataObservation.value_number.is_not(None),
            *([DataObservation.event_start_at.is_not(None), DataObservation.event_start_at < as_of_utc,
               DataObservation.observed_at <= as_of_utc] if as_of_utc is not None else []),
        ).subquery()
        player_rows = db.execute(
            select(DataObservation)
            .join(latest_position_observations,
                  DataObservation.id == latest_position_observations.c.observation_id)
            .where(latest_position_observations.c.row_number == 1)
            .order_by(DataObservation.observed_at.desc(), DataObservation.id.desc())
            .limit(30000)
        ).scalars().all()
        # (defense, position, metric, event, player) -> latest observation
        latest_player_values = {}
        defense_position_names = {}
        position_game_timestamps = {}
        for player_row in player_rows:
            ctx = player_row.context or {}
            defense_id = str(ctx.get("opponent_team_id") or "")
            position = str(ctx.get("position") or "").upper()
            if defense_id not in opponent_ids or position not in position_metrics:
                continue
            if player_row.metric not in position_metrics[position] or player_row.value_number is None:
                continue
            game_key = str(player_row.event_key or "")
            if not game_key:
                continue
            # Event identifiers are not guaranteed to sort chronologically (feeds
            # can use opaque IDs or backfill games). Prefer the actual game start,
            # then the schedule date, and only fall back to observation time.
            game_timestamp = player_row.event_start_at
            if game_timestamp is None:
                raw_game_date = ctx.get("game_date") or ctx.get("game_date_utc")
                if raw_game_date:
                    try:
                        game_timestamp = datetime.fromisoformat(str(raw_game_date).replace("Z", "+00:00"))
                    except ValueError:
                        try:
                            game_timestamp = datetime.combine(
                                date.fromisoformat(str(raw_game_date)[:10]),
                                datetime.min.time(), tzinfo=timezone.utc,
                            )
                        except ValueError:
                            game_timestamp = None
            if game_timestamp is None:
                game_timestamp = player_row.observed_at
            position_game_timestamps.setdefault(game_key, as_utc(game_timestamp).timestamp())
            key = (defense_id, position, player_row.metric, game_key, str(player_row.entity_id))
            latest_player_values.setdefault(key, float(player_row.value_number))
            defense_position_names[defense_id] = ctx.get("opponent_team") or defense_id
        grouped_position_values = {}
        for (defense_id, position, metric_name, game_key, player_id_key), value in latest_player_values.items():
            grouped_position_values.setdefault((defense_id, position, metric_name, game_key), []).append(value)
        for defense_id in sorted(opponent_ids):
            positions = []
            for position in ("QB", "RB", "WR", "TE"):
                metric_games = {}
                for (candidate_defense, candidate_position, metric_name, game_key), player_values in grouped_position_values.items():
                    if candidate_defense == defense_id and candidate_position == position:
                        metric_games.setdefault(metric_name, {})[game_key] = sum(player_values)
                if not metric_games:
                    continue
                summaries = {}
                for metric_name, by_game in metric_games.items():
                    ordered_games = sorted(
                        by_game.items(),
                        key=lambda item: (position_game_timestamps.get(item[0], float("-inf")), item[0]),
                        reverse=True,
                    )
                    sample = [value for _, value in ordered_games]
                    summaries[metric_name] = {
                        "games": len(sample),
                        "average_allowed": round(sum(sample) / len(sample), 2) if sample else None,
                        "last_5_average": round(sum(sample[:5]) / len(sample[:5]), 2) if sample else None,
                    }
                game_counts = set().union(*(set(rows.keys()) for rows in metric_games.values()))
                positions.append({
                    "position": position, "games_sampled": len(game_counts),
                    "production_allowed": summaries,
                })
            if positions:
                opponent_position_defense.append({
                    "team_id": defense_id,
                    "team": defense_position_names.get(defense_id, defense_id),
                    "positions": positions,
                    "note": "Position-group totals from player game logs. Sample coverage depends on ingested players and metrics; not adjusted for pace, opponent quality, or game state.",
                })

    recent_five = values[:5]
    previous_five = values[5:10]
    variance = (sum((value - (sum(values) / len(values))) ** 2 for value in values) / (len(values) - 1)) if len(values) > 1 else None
    volatility = variance ** 0.5 if variance is not None else None
    recent_over_streak = 0
    if line is not None:
        for value in values:
            if value <= line:
                break
            recent_over_streak += 1
    trend = None
    if recent_five and previous_five:
        recent_average = sum(recent_five) / len(recent_five)
        previous_average = sum(previous_five) / len(previous_five)
        trend = {
            "recent_5_average": round(recent_average, 3),
            "previous_5_average": round(previous_average, 3),
            "difference": round(recent_average - previous_average, 3),
            "direction": "up" if recent_average > previous_average else "down" if recent_average < previous_average else "flat",
            "comparison_games": len(recent_five) + len(previous_five),
        }
    recency_weighted_baseline = None
    if len(values) >= 8:
        # The central estimate must not depend on a sportsbook line being supplied.
        # Line-relative frequencies are added only when a line is available.
        # This remains a descriptive baseline, not a calibrated forecast.
        weights = [0.85 ** index for index in range(len(values))]
        total_weight = sum(weights)
        weighted_average = sum(value * weight for value, weight in zip(values, weights)) / total_weight
        weighted_variance = sum(
            weight * (value - weighted_average) ** 2
            for value, weight in zip(values, weights)
        ) / total_weight
        weighted_std_dev = math.sqrt(weighted_variance)
        recency_weighted_baseline = {
            "games_sampled": len(values),
            "estimated_value": round(weighted_average, 3),
            "historical_weighted_over_rate_pct": (
                round(sum(weight for value, weight in zip(values, weights) if value > line) / total_weight * 100, 1)
                if line is not None else None
            ),
            "historical_weighted_under_rate_pct": (
                round(sum(weight for value, weight in zip(values, weights) if value < line) / total_weight * 100, 1)
                if line is not None else None
            ),
            "historical_weighted_push_rate_pct": (
                round(sum(weight for value, weight in zip(values, weights) if value == line) / total_weight * 100, 1)
                if line is not None else None
            ),
            "unweighted_average": round(sum(values) / len(values), 3),
            "last_5_average": round(sum(values[:5]) / min(len(values), 5), 3),
            "weighted_standard_deviation": round(weighted_std_dev, 3),
            "line_gap": round(weighted_average - line, 3) if line is not None else None,
            "line_distance_in_standard_deviations": (
                round((weighted_average - line) / weighted_std_dev, 3)
                if line is not None and weighted_std_dev > 0 else None
            ),
            "one_sd_lower": round(weighted_average - weighted_std_dev, 3),
            "one_sd_upper": round(weighted_average + weighted_std_dev, 3),
            "recency_decay": 0.85,
            "minimum_sample_gate": 8,
            "note": "Recency-weighted historical baseline only. Line-relative rates, when shown, are weighted historical sample frequencies—not calibrated future probabilities. No opponent, workload, injury, pace, or market adjustment is applied.",
        }

    return {
        "player_id": player_id, "sport": sport.strip().lower(), "metric": metric.strip().lower(),
        "line": line, "games_available": len(values),
        "as_of": as_of_utc.isoformat() if as_of_utc is not None else None,
        "point_in_time_mode": as_of_utc is not None,
        "point_in_time_note": (
            "Only game observations with a known kickoff before the cutoff and records observed by the cutoff are included. "
            "Rows without kickoff timestamps are excluded to reduce look-ahead risk; this is a research filter, not proof of a calibrated backtest."
            if as_of_utc is not None else None
        ),
        "consistency": {
            "sample_games": len(values),
            "sample_standard_deviation": round(volatility, 3) if volatility is not None else None,
            "coefficient_of_variation_pct": round(volatility / (sum(values) / len(values)) * 100, 1) if volatility is not None and sum(values) != 0 else None,
            "current_over_streak": recent_over_streak if line is not None else None,
            "note": "Variation and streak describe this sample only; they do not imply future performance."
        },
        "recent_trend": trend,
        "recency_weighted_baseline": recency_weighted_baseline,
        "opponent_splits": opponent_splits,
        "opponent_defense": opponent_defense,
        "opponent_position_defense": opponent_position_defense,
        "requested_opponent_team_id": opponent_team_id.strip() if opponent_team_id else None,
        "requested_opponent_matchup_found": bool(
            opponent_team_id and any(item["team_id"] == opponent_team_id.strip() for item in opponent_position_defense)
        ),
        "player_availability": player_availability,
        "workload": workload,
        "workload_signals": workload_signals if workload_candidates and event_keys else {},
        "opportunity_scenario": opportunity_scenario,
        "game_context": [
            {
                "event_key": row.event_key,
                "game_date": (row.context or {}).get("game_date") or (row.context or {}).get("game_date_utc")
                    or (as_utc(row.event_start_at).isoformat() if row.event_start_at else None),
                "opponent_team": (row.context or {}).get("opponent_team"),
                "home_away": (row.context or {}).get("home_away"),
                "stadium": (row.context or {}).get("stadium"),
                "roof": (row.context or {}).get("roof"),
                "surface": (row.context or {}).get("surface"),
                "temperature_f": (row.context or {}).get("temperature_f"),
                "wind_mph": (row.context or {}).get("wind_mph"),
            }
            for row in games
            if any((row.context or {}).get(key) is not None for key in (
                "opponent_team", "home_away", "stadium", "roof", "surface", "temperature_f", "wind_mph"
            ))
        ],
        "games": [
            {"event_key": row.event_key, "value": row.value_number, "observed_at": as_utc(row.observed_at).isoformat(),
             "game_date": (row.context or {}).get("game_date") or (row.context or {}).get("game_date_utc"),
             "source": row.source}
            for row in games
        ],
        "last_5": summarize(values[:5]), "last_10": summarize(values[:10]),
        "all_returned_games": summarize(values),
        "data_note": "Descriptive results from ingested game-level observations only. Hit rates are historical sample frequencies, not predictive probabilities. NFL opponent defense includes team-level and position-group summaries where player game-log coverage exists; neither is adjusted for all matchup factors or calibrated as a forecast.",
    }


@app.get("/api/data/players/{player_id}/fantasy-baseline")
def get_nfl_fantasy_baseline(
    player_id: str = Path(min_length=1, max_length=120),
    scoring: str = Query(default="ppr", pattern="^(standard|half_ppr|ppr)$"),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Calculate historical NFL fantasy points from observed game-level box-score stats."""
    if scoring not in {"standard", "half_ppr", "ppr"}:
        raise HTTPException(status_code=422, detail="Unsupported NFL fantasy scoring format.")
    rows = db.execute(
        select(DataObservation).where(
            DataObservation.sport == "nfl",
            DataObservation.entity_type == "player",
            DataObservation.entity_id == player_id,
            DataObservation.source == "nflverse",
            DataObservation.event_key.is_not(None),
        ).order_by(DataObservation.observed_at.desc(), DataObservation.id.desc()).limit(5000)
    ).scalars().all()
    scoring_weights = {
        "passing_yards": 0.04, "passing_tds": 4.0, "interceptions": -2.0,
        "rushing_yards": 0.1, "rushing_tds": 6.0,
        "receiving_yards": 0.1, "receiving_tds": 6.0,
        "fumbles_lost": -2.0, "two_point_conversions": 2.0,
    }
    if scoring in {"half_ppr", "ppr"}:
        scoring_weights["receptions"] = 0.5 if scoring == "half_ppr" else 1.0
    by_game = {}
    for row in rows:
        ctx = row.context or {}
        if ctx.get("stat_scope") != "game" or row.value_number is None or row.metric not in scoring_weights:
            continue
        game = by_game.setdefault(row.event_key, {
            "event_key": row.event_key, "stats": {}, "game_date": ctx.get("game_date") or ctx.get("game_date_utc"),
            "opponent": ctx.get("opponent_team"), "home_away": ctx.get("home_away"),
        })
        game["stats"].setdefault(row.metric, float(row.value_number))
    completed = []
    for game in by_game.values():
        if not game["stats"]:
            continue
        points = sum(game["stats"].get(metric, 0.0) * weight for metric, weight in scoring_weights.items())
        metrics_present = sorted(game["stats"])
        metrics_missing = sorted(set(scoring_weights) - set(metrics_present))
        coverage = len(metrics_present) / len(scoring_weights) * 100 if scoring_weights else 100.0
        completed.append({
            "event_key": game["event_key"], "fantasy_points": round(points, 2),
            "game_date": game["game_date"], "opponent": game["opponent"],
            "home_away": game["home_away"], "stat_metrics_present": metrics_present,
            "stat_metrics_missing": metrics_missing,
            "stat_metric_coverage_percent": round(coverage, 1),
        })
    completed.sort(key=lambda game: game["game_date"] or game["event_key"], reverse=True)
    completed = completed[:limit]
    values = [game["fantasy_points"] for game in completed]
    # Opportunity is reported separately from fantasy points: volume can be more
    # informative than a short scoring sample, but is not itself a projection.
    usage_metrics = ["targets", "receptions", "carries", "rushing_attempts",
                     "passing_attempts", "offense_snaps", "snap_pct"]
    usage_by_metric = {}
    for row in rows:
        if row.metric not in usage_metrics or row.value_number is None:
            continue
        if (row.context or {}).get("stat_scope") != "game" or not row.event_key:
            continue
        usage_by_metric.setdefault(row.metric, {}).setdefault(row.event_key, float(row.value_number))
    def usage_summary(metric):
        metric_values = []
        for game in completed:
            value = usage_by_metric.get(metric, {}).get(game["event_key"])
            if value is not None:
                metric_values.append(value)
        def average(sample):
            return round(sum(sample) / len(sample), 2) if sample else None
        recent, previous = metric_values[:5], metric_values[5:10]
        return {
            "games_with_data": len(metric_values),
            "last_5_average": average(recent),
            "last_10_average": average(metric_values[:10]),
            "previous_5_average": average(previous),
            "recent_change": round(average(recent) - average(previous), 2) if recent and previous else None,
            "metric_unit": "percent" if metric == "snap_pct" else "count",
        }
    usage = {metric: usage_summary(metric) for metric in usage_metrics
             if usage_by_metric.get(metric)}
    def fantasy_summary(sample):
        if not sample:
            return {"games": 0, "average": None, "median": None, "minimum": None, "maximum": None}
        ordered = sorted(sample)
        middle = len(ordered) // 2
        median = ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
        return {"games": len(sample), "average": round(sum(sample) / len(sample), 2),
                "median": round(median, 2), "minimum": round(min(sample), 2), "maximum": round(max(sample), 2)}
    return {
        "player_id": player_id, "sport": "nfl", "scoring": scoring,
        "games_available": len(completed), "last_5": fantasy_summary(values[:5]),
        "last_10": fantasy_summary(values[:10]), "all_returned_games": fantasy_summary(values),
        "game_logs": completed,
        "opportunity_usage": usage,
        "scoring_rules": scoring_weights,
        "average_stat_metric_coverage_percent": round(sum(game["stat_metric_coverage_percent"] for game in completed) / len(completed), 1) if completed else None,
        "data_note": "Historical fantasy points calculated from available nflverse game-level box-score metrics. Any scoring metric not present in a game row is currently treated as zero for calculation and listed as missing; this can understate points when the source row is incomplete. Check each game's metric coverage before comparing players. These are not forward projections, DFS salaries, ownership estimates, or lineup-optimized values.",
    }


@app.get("/api/data/providers")
def list_data_providers():
    """List known free sources and their coverage/limitations."""
    return {
        "providers": PROVIDERS,
        "note": "Free-source availability, terms, coverage and freshness can change. Verify licensing before commercial use.",
    }


@app.get("/api/data/scoreboard")
def get_free_scoreboard(
    sport: str = Query(pattern="^(baseball|basketball|soccer|cricket|tennis)$"),
    date_value: str | None = Query(default=None, alias="date"),
):
    """Fetch a limited live scoreboard from a documented free provider."""
    if date_value:
        try:
            date.fromisoformat(date_value)
        except ValueError:
            raise HTTPException(status_code=422, detail="Date must use YYYY-MM-DD format.")
    try:
        return scoreboard(sport, date_value)
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/analysis/nfl-slate")
def get_nfl_daily_slate(
    date_value: str | None = Query(default=None, alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    db: Session = Depends(get_db),
):
    """Return the dated NFL slate with explicit sportsbook-quote coverage, never fabricated prices."""
    try:
        scoreboard_result = espn_scoreboard("nfl", date_value)
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    events = []
    for event in scoreboard_result.get("data", {}).get("events", []):
        if not isinstance(event, dict):
            continue
        event_id = str(event.get("id") or "")
        if not event_id:
            continue
        competition = (event.get("competitions") or [{}])[0]
        competitors = competition.get("competitors") or []
        home = next((item for item in competitors if item.get("homeAway") == "home"), None)
        away = next((item for item in competitors if item.get("homeAway") == "away"), None)
        status_obj = competition.get("status") or event.get("status") or {}
        status_type = status_obj.get("type") or {}
        event_key = f"espn:nfl:nfl:{event_id}"
        quote_rows = db.scalars(
            select(MarketOddsSnapshot).where(
                MarketOddsSnapshot.sport == "nfl",
                MarketOddsSnapshot.event_key == event_key,
            ).order_by(MarketOddsSnapshot.observed_at.desc())
        ).all()
        latest_quotes = {}
        for quote in quote_rows:
            # A book may offer several alternate spread/total lines for one selection.
            # Keep each distinct line and market name rather than collapsing them.
            key = (
                quote.market_type, quote.market_name, quote.selection,
                quote.line_value, quote.bookmaker,
            )
            if key not in latest_quotes:
                latest_quotes[key] = quote
        market_quote_counts = {}
        market_bookmakers = {}
        newest_quote_at = None
        for quote in latest_quotes.values():
            market_quote_counts[quote.market_type] = market_quote_counts.get(quote.market_type, 0) + 1
            market_bookmakers.setdefault(quote.market_type, set()).add(quote.bookmaker)
            observed = as_utc(quote.observed_at)
            if newest_quote_at is None or observed > newest_quote_at:
                newest_quote_at = observed
        events.append({
            "event_id": event_id,
            "event_key": event_key,
            "name": event.get("name") or event_id,
            "event_start_at": event.get("date"),
            "status": status_type.get("description") or status_type.get("detail") or "Scheduled",
            "completed": bool(status_type.get("completed")),
            "home_team": {
                "id": str((home or {}).get("team", {}).get("id") or ""),
                "name": (home or {}).get("team", {}).get("displayName"),
                "score": (home or {}).get("score"),
            },
            "away_team": {
                "id": str((away or {}).get("team", {}).get("id") or ""),
                "name": (away or {}).get("team", {}).get("displayName"),
                "score": (away or {}).get("score"),
            },
            "venue": (competition.get("venue") or {}).get("fullName"),
            "odds_coverage": {
                "stored_quote_count": len(latest_quotes),
                "market_quote_counts": dict(sorted(market_quote_counts.items())),
                "bookmakers_by_market": {
                    market: sorted(bookmakers)
                    for market, bookmakers in sorted(market_bookmakers.items())
                },
                "newest_quote_at": newest_quote_at.isoformat() if newest_quote_at else None,
                "markets_available": sorted(market_quote_counts),
                "has_moneyline": market_quote_counts.get("moneyline", 0) > 0,
                "has_spread": market_quote_counts.get("spread", 0) > 0,
                "has_total": market_quote_counts.get("total", 0) > 0,
            },
            "model_status": "research_only_not_ranked",
        })
    return {
        "sport": "nfl",
        "date": date_value,
        "provider": scoreboard_result.get("provider"),
        "checked_at": scoreboard_result.get("checked_at"),
        "source_url": scoreboard_result.get("source_url"),
        "events": events,
        "event_count": len(events),
        "events_with_any_stored_odds": sum(1 for event in events if event["odds_coverage"]["stored_quote_count"]),
        "warning": "Schedule and scores are supplied by ESPN public data. Stored quotes are shown only when an exact event-key match exists. Missing odds are not inferred; this slate does not generate or recommend bets.",
    }


@app.get("/api/data/venues/{venue_name}")
def get_venue_metadata(
    venue_name: str = Path(min_length=2, max_length=120),
    roof_status: str | None = Query(default=None, pattern="^(open|closed)$"),
):
    """Resolve known stadium roof/enclosure facts; never guess retractable roof position."""
    venue = find_venue(venue_name)
    return annotate_roof_status(venue, roof_status)


@app.get("/api/data/event-context")
def get_event_context(
    venue_name: str = Query(min_length=2, max_length=120),
    event_date: str = Query(alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    event_hour: int | None = Query(default=None, ge=0, le=23),
    roof_status: str | None = Query(default=None, pattern="^(open|closed)$"),
):
    """Combine verified venue roof facts with weather only when outdoor exposure is known."""
    venue = annotate_roof_status(find_venue(venue_name), roof_status)
    weather = None
    weather_decision = "not_used"
    if venue.get("weather_impact") == "outdoor_conditions_apply" and venue.get("coordinates"):
        coords = venue["coordinates"]
        try:
            weather = event_weather(coords["latitude"], coords["longitude"], event_date, event_hour)
            weather_decision = "usable_as_outdoor_game_conditions"
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    elif venue.get("weather_impact") == "not_applicable_to_play":
        weather_decision = "ignored_indoor_game"
    elif venue.get("weather_impact") == "unknown_until_roof_status_confirmed":
        weather_decision = "blocked_until_retractable_roof_status_confirmed"
    else:
        weather_decision = "blocked_until_venue_is_verified"
    return {
        "venue": venue,
        "weather": weather,
        "weather_decision": weather_decision,
        "prediction_guardrail": "Do not use outdoor weather in an indoor game prediction. For retractable roofs, require verified game-time roof status; unknown means weather is not applied.",
    }


@app.get("/api/data/weather")
def get_event_weather(
    latitude: float = Query(ge=-90, le=90),
    longitude: float = Query(ge=-180, le=180),
    event_date: str = Query(alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    event_hour: int | None = Query(default=None, ge=0, le=23),
):
    """Fetch forecast or historical hourly weather for a venue coordinate."""
    try:
        return event_weather(latitude, longitude, event_date, event_hour)
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/data/mlb/scoreboard/refresh")
def refresh_mlb_scoreboard(
    date_value: str = Query(alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Fetch MLB games and persist normalized event status and team scores."""
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Sports data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid sports data import key is required.")
    try:
        result = mlb_scoreboard(date_value)
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Date must use YYYY-MM-DD format.") from exc
    observations = result.get("normalized_observations", [])
    inserted, skipped = persist_observations(db, observations)
    return {
        "provider": "mlb_stats_api", "date": date_value,
        "games_returned": result["games_returned"],
        "observations_received": len(observations),
        "observations_inserted": inserted,
        "observations_already_present": skipped,
        "observations_updated_or_refreshed": skipped,
        "fetched_at": result["checked_at"],
    }


@app.get("/api/data/mlb/player/{person_id}/stats")
def get_mlb_player_stats(
    person_id: int = Path(ge=1),
    season: int = Query(ge=1876, le=2100),
    group: str = Query(default="hitting", pattern="^(hitting|pitching|fielding)$"),
    stats: str = Query(default="season", pattern="^(season|gameLog|yearByYear)$"),
):
    try:
        return mlb_player_stats(person_id, season, group, stats)
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/data/mlb/player/{person_id}/stats/refresh")
def refresh_mlb_player_stats(
    person_id: int = Path(ge=1),
    season: int = Query(ge=1876, le=2100),
    group: str = Query(default="hitting", pattern="^(hitting|pitching|fielding)$"),
    stats: str = Query(default="season", pattern="^(season|gameLog|yearByYear)$"),
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Fetch MLB player stats and store normalized observations in one protected operation."""
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Sports data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid sports data import key is required.")
    try:
        result = mlb_player_stats(person_id, season, group, stats)
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    observations = result.get("normalized_observations", [])
    if stats == "gameLog":
        game_dates = sorted({
            str(row.get("context", {}).get("game_date") or "")[:10]
            for row in observations
            if row.get("event_key", "").startswith("mlb:")
            and row.get("context", {}).get("game_date")
        })
        mlb_games_by_date = {}
        espn_events_by_date = {}
        for game_day in game_dates:
            try:
                mlb_day = mlb_scoreboard(game_day)
                espn_day = espn_scoreboard("mlb", game_day)
            except ProviderError:
                continue
            mlb_games = {}
            for block in (mlb_day.get("data", {}).get("dates") or []):
                for game in (block.get("games") or []):
                    game_pk = game.get("gamePk")
                    teams = game.get("teams") or {}
                    names = {
                        str(((teams.get(side) or {}).get("team") or {}).get("name") or "").casefold()
                        for side in ("away", "home")
                    } - {""}
                    if game_pk is not None and len(names) == 2:
                        mlb_games[str(game_pk)] = names
            espn_events = []
            for event in (espn_day.get("data", {}).get("events") or []):
                competition = (event.get("competitions") or [{}])[0]
                names = {
                    str((item.get("team") or {}).get("displayName") or "").casefold()
                    for item in (competition.get("competitors") or [])
                } - {""}
                event_id = event.get("id")
                if event_id and len(names) == 2:
                    espn_events.append((str(event_id), names))
            mlb_games_by_date[game_day] = mlb_games
            espn_events_by_date[game_day] = espn_events
        aliases = {}
        for observation in observations:
            native_key = observation.get("event_key") or ""
            game_pk = native_key.removeprefix("mlb:")
            game_day = str(observation.get("context", {}).get("game_date") or "")[:10]
            game_teams = mlb_games_by_date.get(game_day, {}).get(game_pk)
            if not game_teams:
                continue
            matches = [
                event_id for event_id, event_teams in espn_events_by_date.get(game_day, [])
                if event_teams == game_teams
            ]
            if len(matches) == 1:
                aliases[native_key] = f"espn:baseball:MLB:{matches[0]}"
        aliased_observations = []
        for observation in observations:
            alias = aliases.get(observation.get("event_key") or "")
            if not alias:
                continue
            aliased = dict(observation)
            aliased["event_key"] = alias
            aliased["source_record_id"] = f"{observation['source_record_id']}:espn:{alias.rsplit(':', 1)[-1]}"
            aliased["context"] = {
                **(observation.get("context") or {}),
                "event_key_alias_of": observation["event_key"],
            }
            aliased_observations.append(aliased)
        observations.extend(aliased_observations)
    inserted, skipped = persist_observations(db, observations)
    return {
        "provider": "mlb_stats_api",
        "person_id": person_id,
        "season": season,
        "group": group,
        "split": stats,
        "fetched_at": result["checked_at"],
        "observations_received": len(observations),
        "observations_inserted": inserted,
        "observations_already_present": skipped,
        "note": "Provider data has been stored with source provenance; it is not automatically a betting recommendation.",
    }


@app.get("/api/data/mlb/team/{team_id}/roster")
def get_mlb_team_roster(
    team_id: int = Path(ge=1),
    season: int = Query(ge=1876, le=2100),
    roster_type: str = Query(default="active", pattern="^(active|40Man|nonRoster)$"),
):
    try:
        return mlb_team_roster(team_id, season, roster_type)
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/data/mlb/team/{team_id}/roster/refresh")
def refresh_mlb_team_roster(
    team_id: int = Path(ge=1),
    season: int = Query(ge=1876, le=2100),
    roster_type: str = Query(default="active", pattern="^(active|40Man|nonRoster)$"),
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Fetch and persist normalized MLB roster membership and player positions."""
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Sports data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid sports data import key is required.")
    try:
        result = mlb_team_roster(team_id, season, roster_type)
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    observations = result.get("normalized_observations", [])
    inserted, skipped = persist_observations(db, observations)
    return {
        "provider": "mlb_stats_api",
        "team_id": team_id,
        "season": season,
        "roster_type": roster_type,
        "fetched_at": result["checked_at"],
        "players_returned": len(result["data"].get("roster", [])),
        "observations_inserted": inserted,
        "observations_already_present": skipped,
    }


@app.get("/api/data/pro/{sport}/{resource}")
def get_priority_sports_data(
    sport: str = Path(pattern="^(nfl|ncaab|nhl)$"),
    resource: str = Path(min_length=3, max_length=30),
    date_value: str | None = Query(default=None, alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    season: int | None = Query(default=None, ge=2001, le=2100),
    game_id: int | None = Query(default=None, ge=1),
    team: str | None = Query(default=None, min_length=2, max_length=3),
    player_id: int | None = Query(default=None, ge=1),
    stat_path: str | None = Query(default=None, max_length=30),
):
    """Fetch priority-season data from free NFL, NCAA men's basketball and NHL sources."""
    try:
        if sport == "nfl":
            result = nflverse_data(resource, season)
        elif sport == "ncaab":
            result = ncaa_basketball_data(resource, date_value, season, game_id, stat_path)
        else:
            result = nhl_data(resource, date_value, game_id, team, player_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return result


@app.post("/api/data/pro/{sport}/{resource}/refresh")
def refresh_priority_sports_data(
    sport: str = Path(pattern="^(nfl|ncaab|nhl)$"),
    resource: str = Path(min_length=3, max_length=30),
    date_value: str | None = Query(default=None, alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    season: int | None = Query(default=None, ge=2001, le=2100),
    game_id: int | None = Query(default=None, ge=1),
    team: str | None = Query(default=None, min_length=2, max_length=3),
    player_id: int | None = Query(default=None, ge=1),
    stat_path: str | None = Query(default=None, max_length=30),
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Fetch and persist normalized NFL or NHL observations using the server-side import key."""
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Sports data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid sports data import key is required.")
    try:
        if sport == "nfl":
            result = nflverse_data(resource, season)
            observations = normalize_nfl_rows(resource, result["data"], result["checked_at"])
            if resource in {"player_stats", "play_by_play", "snap_counts", "team_stats"}:
                if resource == "snap_counts":
                    roster_result = nflverse_data("rosters", season)
                    pfr_to_gsis = {
                        str(roster.get("pfr_id")): str(roster.get("gsis_id"))
                        for roster in roster_result.get("data", [])
                        if roster.get("pfr_id") and roster.get("gsis_id")
                    }
                    for observation in observations:
                        pfr_id = str(observation.get("entity_id") or "")
                        gsis_id = pfr_to_gsis.get(pfr_id)
                        if gsis_id:
                            context = observation.get("context") or {}
                            context["pfr_player_id"] = pfr_id
                            observation["context"] = context
                            observation["entity_id"] = gsis_id
                schedule_result = nflverse_data("schedules", season)
                today = datetime.now(timezone.utc).date()
                recent_schedule_rows = []
                schedule_context_by_game = {}
                schedule_dates = set()
                for schedule_row in schedule_result.get("data", []):
                    game_id_value = schedule_row.get("game_id")
                    game_day_value = schedule_row.get("game_date") or schedule_row.get("gameday")
                    if not game_id_value or not game_day_value:
                        continue
                    schedule_context_by_game[str(game_id_value)] = {
                        "away_team": str(schedule_row.get("away_team") or "").upper(),
                        "home_team": str(schedule_row.get("home_team") or "").upper(),
                        "game_date": str(game_day_value),
                        "season_type": schedule_row.get("season_type"),
                        "game_type": schedule_row.get("game_type"),
                        "week": schedule_row.get("week"),
                        "roof": schedule_row.get("roof"),
                        "surface": schedule_row.get("surface"),
                        "stadium": schedule_row.get("stadium"),
                        "location": schedule_row.get("location"),
                        "temperature_f": schedule_row.get("temp"),
                        "wind_mph": schedule_row.get("wind"),
                        "divisional_game": schedule_row.get("div_game"),
                    }
                    try:
                        game_day = datetime.fromisoformat(str(game_day_value).replace("Z", "+00:00")).date()
                    except ValueError:
                        try:
                            game_day = date.fromisoformat(str(game_day_value)[:10])
                        except ValueError:
                            continue
                    if today - timedelta(days=14) <= game_day <= today:
                        recent_schedule_rows.append((str(game_id_value), game_day, {
                            str(schedule_row.get("away_team") or "").upper(),
                            str(schedule_row.get("home_team") or "").upper(),
                        }))
                        schedule_dates.add(game_day.isoformat())
                espn_events_by_date = {}
                for game_day in sorted(schedule_dates):
                    try:
                        espn_result = espn_league_scoreboard("football", "nfl", game_day)
                    except ProviderError:
                        continue
                    for espn_event in (espn_result["data"].get("events") or []):
                        competition = (espn_event.get("competitions") or [{}])[0]
                        event_teams = {
                            str((item.get("team") or {}).get("abbreviation") or "").upper()
                            for item in (competition.get("competitors") or [])
                        } - {""}
                        event_id = espn_event.get("id")
                        if event_id and len(event_teams) == 2:
                            espn_events_by_date.setdefault(game_day, []).append((
                                str(event_id), event_teams, espn_event.get("date") or competition.get("date")
                            ))
                nfl_event_aliases = {}
                for game_id_value, game_day, game_teams in recent_schedule_rows:
                    if len(game_teams) != 2:
                        continue
                    matches = [
                        (event_id, event_start) for event_id, event_teams, event_start
                        in espn_events_by_date.get(game_day.isoformat(), [])
                        if event_teams == game_teams
                    ]
                    if len(matches) == 1:
                        nfl_event_aliases[f"nfl:{game_id_value}"] = f"espn:football:NFL:{matches[0][0]}"
                        if matches[0][1]:
                            schedule_context_by_game[game_id_value]["event_start_at"] = matches[0][1]
                # Attach opponent and venue context from the official nflverse schedule.
                # This is based on game_id + team identity, never inferred from the score.
                for observation in observations:
                    context = observation.get("context") or {}
                    game_id_value = context.get("game_id")
                    schedule_context = schedule_context_by_game.get(str(game_id_value)) if game_id_value else None
                    team = str(context.get("team") or "").upper()
                    if not schedule_context:
                        continue
                    raw_start = schedule_context.get("event_start_at") or schedule_context.get("game_date")
                    if raw_start:
                        try:
                            parsed_start = datetime.fromisoformat(str(raw_start).replace("Z", "+00:00"))
                            if parsed_start.tzinfo is None:
                                parsed_start = parsed_start.replace(tzinfo=timezone.utc)
                            observation["event_start_at"] = parsed_start
                        except ValueError:
                            pass
                    context.update({
                        "game_date": schedule_context["game_date"],
                        "season_type": schedule_context.get("season_type"),
                        "game_type": schedule_context.get("game_type"),
                        "week": schedule_context.get("week") or context.get("week"),
                        "roof": schedule_context.get("roof"),
                        "surface": schedule_context.get("surface"),
                        "stadium": schedule_context.get("stadium"),
                        "location": schedule_context.get("location"),
                        "temperature_f": schedule_context.get("temperature_f"),
                        "wind_mph": schedule_context.get("wind_mph"),
                        "divisional_game": schedule_context.get("divisional_game"),
                    })
                    if not team:
                        observation["context"] = context
                        continue
                    away_team = schedule_context["away_team"]
                    home_team = schedule_context["home_team"]
                    if team == away_team:
                        context.update({
                            "opponent_team": home_team, "opponent_team_id": home_team,
                            "home_away": "away", "game_date": schedule_context["game_date"],
                        })
                    elif team == home_team:
                        context.update({
                            "opponent_team": away_team, "opponent_team_id": away_team,
                            "home_away": "home", "game_date": schedule_context["game_date"],
                        })
                    observation["context"] = context
                aliased_observations = []
                for observation in observations:
                    alias = nfl_event_aliases.get(observation.get("event_key"))
                    if not alias:
                        continue
                    aliased = dict(observation)
                    aliased["event_key"] = alias
                    aliased["source_record_id"] = f"{observation['source_record_id']}:espn:{alias.rsplit(':', 1)[-1]}"
                    aliased["context"] = {**(observation.get("context") or {}), "event_key_alias_of": observation["event_key"]}
                    aliased_observations.append(aliased)
                observations.extend(aliased_observations)
        elif sport == "ncaab":
            if resource not in {"scoreboard", "stats", "boxscores"}:
                raise ValueError("NCAAB refresh currently supports scoreboard, stats and boxscores.")
            if resource == "boxscores":
                if not date_value:
                    raise ValueError("NCAAB boxscore refresh requires a date in YYYY-MM-DD format.")
                result = espn_league_scoreboard("basketball", "mens-college-basketball", date_value)
                observations = []
                summary_urls = []
                for event in (result.get("data", {}).get("events") or [])[:30]:
                    if not isinstance(event, dict) or not event.get("id"):
                        continue
                    competition = (event.get("competitions") or [{}])[0]
                    status = competition.get("status") or event.get("status") or {}
                    status_type = status.get("type") or {}
                    state_name = str(status_type.get("name") or "").casefold()
                    state_code = str(status_type.get("state") or "").casefold()
                    completed = status_type.get("completed") is True or "final" in state_name
                    in_progress = status_type.get("completed") is False and (
                        state_code == "in" or "in_progress" in state_name or "half" in state_name or "ot" in state_name
                    )
                    if not (completed or in_progress):
                        continue
                    summary = espn_ncaab_event_summary(str(event["id"]))
                    observations.extend(normalize_espn_ncaab_boxscore(
                        summary["data"], str(event["id"]), summary["checked_at"]
                    ))
                    summary_urls.append(summary["source_url"])
                result = {**result, "boxscore_source_urls": summary_urls}
            else:
                result = ncaa_basketball_data(resource, date_value, season, game_id, stat_path)
                if resource == "scoreboard":
                    observations = normalize_ncaab_scoreboard(result["data"], result["checked_at"])
                else:
                    if not stat_path:
                        raise ValueError("NCAAB stats refresh requires stat_path such as team/28 or individual/20.")
                    observations = normalize_ncaab_stats(result["data"], stat_path, season or datetime.now(timezone.utc).year, result["checked_at"])
        else:
            if resource == "boxscores":
                score_result = nhl_data("score", date_value, game_id, team, player_id)
                observations = normalize_nhl_scoreboard(score_result["data"], score_result["checked_at"])
                boxscore_urls = []
                odds_event_keys = {}
                try:
                    espn_result = espn_league_scoreboard("hockey", "nhl", date_value)
                    for espn_event in (espn_result["data"].get("events") or []):
                        competition = (espn_event.get("competitions") or [{}])[0]
                        competitors = competition.get("competitors") or []
                        abbreviations = {
                            str((item.get("team") or {}).get("abbreviation") or "").upper()
                            for item in competitors
                        }
                        names = {
                            str((item.get("team") or {}).get("displayName") or "").casefold()
                            for item in competitors
                        }
                        event_id = espn_event.get("id")
                        if event_id and len(abbreviations - {""}) == 2:
                            odds_event_keys[str(event_id)] = (abbreviations, names)
                except ProviderError:
                    # Native NHL event keys remain usable if ESPN's optional crosswalk is unavailable.
                    odds_event_keys = {}
                active_states = {"LIVE", "CRIT", "FINAL", "OFF", "OVER"}
                for game in (score_result["data"].get("games") or []):
                    if not isinstance(game, dict):
                        continue
                    current_state = str(game.get("gameState") or game.get("gameScheduleState") or "").upper()
                    current_game_id = game.get("id")
                    if current_game_id is None or current_state not in active_states:
                        continue
                    boxscore_result = nhl_data("boxscore", game_id=int(current_game_id))
                    native_rows = normalize_nhl_boxscore(
                        boxscore_result["data"], int(current_game_id), boxscore_result["checked_at"],
                        game_context={"awayTeam": game.get("awayTeam") or {}, "homeTeam": game.get("homeTeam") or {}},
                    )
                    observations.extend(native_rows)
                    game_teams = [game.get("awayTeam") or {}, game.get("homeTeam") or {}]
                    game_abbreviations = {
                        str(item.get("abbrev") or "").upper() for item in game_teams
                    }
                    game_names = {
                        str(((item.get("name") or {}).get("default") if isinstance(item.get("name"), dict) else item.get("name")) or "").casefold()
                        for item in game_teams
                    }
                    matches = [
                        event_id for event_id, (abbreviations, names) in odds_event_keys.items()
                        if game_abbreviations == abbreviations or (game_names - {""} and game_names == names)
                    ]
                    if len(matches) == 1:
                        odds_event_key = f"espn:hockey:NHL:{matches[0]}"
                        observations.extend(normalize_nhl_boxscore(
                            boxscore_result["data"], int(current_game_id),
                            boxscore_result["checked_at"], event_key_override=odds_event_key,
                            game_context={"awayTeam": game.get("awayTeam") or {}, "homeTeam": game.get("homeTeam") or {}},
                        ))
                    boxscore_urls.append(boxscore_result["source_url"])
                result = {
                    "provider": score_result["provider"],
                    "checked_at": score_result["checked_at"],
                    "source_url": score_result["source_url"],
                    "boxscore_source_urls": boxscore_urls,
                }
            else:
                result = nhl_data(resource, date_value, game_id, team, player_id)
            if resource == "boxscores":
                pass
            elif resource == "score":
                observations = normalize_nhl_scoreboard(result["data"], result["checked_at"])
            elif resource == "boxscore":
                if not game_id:
                    raise ValueError("NHL boxscore refresh requires game_id.")
                observations = normalize_nhl_boxscore(result["data"], game_id, result["checked_at"])
            elif resource == "roster":
                if not team:
                    raise ValueError("NHL roster refresh requires a three-letter team abbreviation.")
                observations = normalize_nhl_roster(result["data"], team, result["checked_at"])
            elif resource in {"skater_leaders", "goalie_leaders"}:
                observations = normalize_nhl_leaders(result["data"], resource, result["checked_at"])
            elif resource == "player":
                if not player_id:
                    raise ValueError("NHL player refresh requires player_id.")
                observations = normalize_nhl_player_landing(result["data"], player_id, result["checked_at"])
            else:
                raise ValueError("NHL refresh currently supports score, roster, player, skater_leaders and goalie_leaders.")
        inserted, skipped = persist_observations(db, observations)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "sport": sport, "resource": resource, "provider": result["provider"],
        "observations_received": len(observations),
        "observations_inserted": inserted, "observations_already_present": skipped,
        "fetched_at": result["checked_at"], "source_url": result["source_url"],
    }


@app.get("/api/data/sportscore/{resource}")
def get_sportscore_data(
    resource: str = Path(pattern="^(match|team|standings|topscorers|player|leaders|team-leaders|bracket|tracker)$"),
    sport: str = Query(pattern="^(soccer|football|basketball|cricket|tennis)$"),
    slug: str | None = Query(default=None, min_length=1, max_length=120),
    match_id: str | None = Query(default=None, alias="id", min_length=1, max_length=120),
    limit: int = Query(default=20, ge=1, le=50),
    stat: str | None = Query(default=None, pattern="^(goals|assists)$"),
):
    """Access documented SportScore match, player, standings and leader endpoints."""
    try:
        return sportscore_data(resource, sport, slug, match_id, limit, stat)
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/picks", response_model=PickRead, status_code=status.HTTP_201_CREATED)
def create_pick(payload: PickCreate, db: Session = Depends(get_db)):
    if as_utc(payload.event_start_at) <= datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Picks must be recorded before the event starts.")
    pick = Pick(
        event=payload.event.strip(),
        sport=payload.sport.strip(),
        market=payload.market.strip(),
        selection=payload.selection.strip(),
        odds_american=payload.odds_american,
        line_value=payload.line_value,
        tier=payload.tier,
        stake=STAKE_BY_TIER[payload.tier],
        event_start_at=payload.event_start_at,
    )
    db.add(pick)
    db.commit()
    db.refresh(pick)
    return pick


@app.get("/api/picks", response_model=list[PickRead])
def list_picks(db: Session = Depends(get_db)):
    return list(db.scalars(select(Pick).order_by(Pick.created_at.desc())).all())


@app.post("/api/picks/{pick_id}/settle", response_model=PickRead)
def settle_pick(pick_id: int, payload: SettleRequest, db: Session = Depends(get_db)):
    pick = db.get(Pick, pick_id)
    if pick is None:
        raise HTTPException(status_code=404, detail="Pick not found.")
    if pick.result != "pending":
        raise HTTPException(status_code=409, detail="This pick has already been settled.")
    if as_utc(pick.event_start_at) > datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="A pick cannot be settled before its event starts.")
    pick.result = payload.result
    pick.settled_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(pick)
    return pick





@app.post("/api/picks/{pick_id}/odds-snapshots", response_model=OddsSnapshotRead, status_code=status.HTTP_201_CREATED)
def record_pick_odds_snapshot(
    pick_id: int,
    payload: OddsSnapshotCreate,
    db: Session = Depends(get_db),
):
    pick = db.get(Pick, pick_id)
    if pick is None:
        raise HTTPException(status_code=404, detail="Pick not found.")
    observed_at = as_utc(payload.observed_at)
    event_start = as_utc(pick.event_start_at)
    now = datetime.now(timezone.utc)
    if observed_at > now:
        raise HTTPException(status_code=400, detail="Odds snapshots cannot be timestamped in the future.")
    if observed_at > event_start:
        raise HTTPException(status_code=400, detail="Odds snapshots must be recorded no later than the event start.")
    if payload.snapshot_type == "closing":
        existing = db.scalar(select(PickOddsSnapshot).where(
            PickOddsSnapshot.pick_id == pick_id,
            PickOddsSnapshot.bookmaker == payload.bookmaker.strip(),
            PickOddsSnapshot.snapshot_type == "closing",
        ))
        if existing is not None:
            raise HTTPException(status_code=409, detail="A closing snapshot for this bookmaker is already recorded.")
    snapshot = PickOddsSnapshot(
        pick_id=pick_id,
        bookmaker=payload.bookmaker.strip(),
        source=payload.source.strip(),
        odds_american=payload.odds_american,
        line_value=payload.line_value,
        snapshot_type=payload.snapshot_type,
        observed_at=observed_at,
    )
    db.add(snapshot)
    db.commit()
    db.refresh(snapshot)
    return snapshot


@app.get("/api/picks/{pick_id}/odds-snapshots", response_model=list[OddsSnapshotRead])
def list_pick_odds_snapshots(pick_id: int, db: Session = Depends(get_db)):
    if db.get(Pick, pick_id) is None:
        raise HTTPException(status_code=404, detail="Pick not found.")
    return list(db.scalars(
        select(PickOddsSnapshot)
        .where(PickOddsSnapshot.pick_id == pick_id)
        .order_by(PickOddsSnapshot.observed_at.asc(), PickOddsSnapshot.id.asc())
    ).all())


@app.get("/api/picks/{pick_id}/clv", response_model=ClosingLineValueSummary)
def get_pick_clv(pick_id: int, db: Session = Depends(get_db)):
    pick = db.get(Pick, pick_id)
    if pick is None:
        raise HTTPException(status_code=404, detail="Pick not found.")
    snapshots = list(db.scalars(
        select(PickOddsSnapshot).where(
            PickOddsSnapshot.pick_id == pick_id,
            PickOddsSnapshot.snapshot_type == "closing",
        ).order_by(PickOddsSnapshot.bookmaker.asc())
    ).all())
    entry_probability = (100 / (pick.odds_american + 100) * 100) if pick.odds_american > 0 else (abs(pick.odds_american) / (abs(pick.odds_american) + 100) * 100)
    closing = []
    for snapshot in snapshots:
        closing_probability = (100 / (snapshot.odds_american + 100) * 100) if snapshot.odds_american > 0 else (abs(snapshot.odds_american) / (abs(snapshot.odds_american) + 100) * 100)
        same_line = pick.line_value == snapshot.line_value
        closing.append({
            "bookmaker": snapshot.bookmaker,
            "source": snapshot.source,
            "closing_odds_american": snapshot.odds_american,
            "closing_line_value_percentage_points": round(closing_probability - entry_probability, 2) if same_line else None,
            "same_line_comparison": same_line,
            "closing_observed_at": snapshot.observed_at,
        })
    return {
        "pick_id": pick.id,
        "entry_odds_american": pick.odds_american,
        "entry_implied_probability_percent": round(entry_probability, 2),
        "closing_snapshots": closing,
        "note": "Price-only CLV: positive means the closing market implied a higher probability for your selection than when you recorded it. Comparisons are shown only when the line value matches exactly; this does not remove bookmaker margin.",
    }


@app.post(
    "/api/parlays/moneyline",
    response_model=MoneylineParlayRead,
    status_code=status.HTTP_201_CREATED,
)
def create_moneyline_parlay(payload: MoneylineParlayCreate, db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    if any(as_utc(leg.event_start_at) <= now for leg in payload.legs):
        raise HTTPException(status_code=400, detail="Every parlay leg must be recorded before its event starts.")
    parlay = MoneylineParlay(
        category=payload.category,
        stake=payload.stake,
        combined_odds_american=combined_american_odds(payload.legs),
        event_start_at=max(payload.legs, key=lambda leg: as_utc(leg.event_start_at)).event_start_at,
        legs=[
            MoneylineParlayLeg(
                event=leg.event.strip(),
                sport=leg.sport.strip(),
                selection=leg.selection.strip(),
                odds_american=leg.odds_american,
            )
            for leg in payload.legs
        ],
    )
    db.add(parlay)
    db.commit()
    db.refresh(parlay)
    return parlay


@app.get("/api/parlays/moneyline", response_model=list[MoneylineParlayRead])
def list_moneyline_parlays(db: Session = Depends(get_db)):
    statement = (
        select(MoneylineParlay)
        .options(selectinload(MoneylineParlay.legs))
        .order_by(MoneylineParlay.created_at.desc())
    )
    return list(db.scalars(statement).all())


@app.post("/api/parlays/moneyline/{parlay_id}/settle", response_model=MoneylineParlayRead)
def settle_moneyline_parlay(
    parlay_id: int,
    payload: SettleRequest,
    db: Session = Depends(get_db),
):
    statement = (
        select(MoneylineParlay)
        .options(selectinload(MoneylineParlay.legs))
        .where(MoneylineParlay.id == parlay_id)
    )
    parlay = db.scalar(statement)
    if parlay is None:
        raise HTTPException(status_code=404, detail="Moneyline parlay not found.")
    if parlay.result != "pending":
        raise HTTPException(status_code=409, detail="This parlay has already been settled.")
    if as_utc(parlay.event_start_at) > datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Wait until every parlay event has started before entering a result.")
    parlay.result = payload.result
    parlay.settled_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(parlay)
    return parlay



@app.post("/api/backtest/historical/import", status_code=status.HTTP_201_CREATED)
def import_historical_moneyline(
    payload: HistoricalMoneylineImport,
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Historical data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid historical import key is required.")
    existing = set(
        db.execute(
            select(
                HistoricalMoneylineOutcome.event_key,
                HistoricalMoneylineOutcome.selection,
                HistoricalMoneylineOutcome.bookmaker,
                HistoricalMoneylineOutcome.is_closing_line,
            )
        ).all()
    )
    records = []
    seen = set(existing)
    skipped = 0
    for row in payload.outcomes:
        key = (
            row.event_key.strip(),
            row.selection.strip(),
            row.bookmaker.strip(),
            row.is_closing_line,
        )
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        records.append(HistoricalMoneylineOutcome(
            event_key=key[0],
            sport=row.sport.strip(),
            league=row.league.strip(),
            event_start_at=row.event_start_at,
            selection=key[1],
            odds_american=row.odds_american,
            result=row.result,
            bookmaker=key[2],
            is_closing_line=row.is_closing_line,
        ))
    db.add_all(records)
    db.commit()
    return {"imported": len(records), "skipped_duplicates": skipped}


@app.post("/api/data/settle-market-history")
def settle_market_history(
    sport: str | None = None,
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Convert completed scoreboard results plus the latest pregame odds into clearly labeled proxy backtest rows."""
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Sports data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid sports data import key is required.")

    odds_query = select(MarketOddsSnapshot).where(
        MarketOddsSnapshot.event_start_at.is_not(None),
        MarketOddsSnapshot.event_start_at < datetime.now(timezone.utc),
    )
    if sport:
        odds_query = odds_query.where(MarketOddsSnapshot.sport == sport.strip().lower())
    quotes = db.execute(odds_query.order_by(MarketOddsSnapshot.observed_at.asc())).scalars().all()

    event_keys = {quote.event_key for quote in quotes}
    if not event_keys:
        return {"events_checked": 0, "outcomes_created": 0, "skipped_unsettled": 0,
                "skipped_without_scores": 0, "price_basis": "latest_pre_event_snapshot",
                "note": "No stored pregame odds snapshots were available."}

    observations = db.execute(
        select(DataObservation).where(
            DataObservation.event_key.in_(event_keys),
        ).order_by(DataObservation.observed_at.desc())
    ).scalars().all()
    event_parts = {}
    event_player_stats = {}
    for observation in observations:
        if observation.entity_type == "player":
            event_player_stats.setdefault(observation.event_key, []).append(observation)
            continue
        if observation.metric in {"game_status", "home_score", "away_score"}:
            parts = event_parts.setdefault(observation.event_key, {})
            parts.setdefault(observation.metric, observation)

    final_states = {"final", "off", "completed", "complete", "game over", "finished"}
    outcomes_created = skipped_unsettled = skipped_without_scores = 0
    player_props_settled = 0
    player_props_skipped_missing_line = 0
    player_props_skipped_missing_direction = 0
    player_props_skipped_unknown_market = 0
    player_props_skipped_missing_or_ambiguous_stat = 0
    processed_events = set()
    for event_key in event_keys:
        parts = event_parts.get(event_key, {})
        status_row = parts.get("game_status")
        home = parts.get("home_score")
        away = parts.get("away_score")
        if not status_row or (status_row.value_text or "").strip().lower() not in final_states:
            skipped_unsettled += 1
            continue
        has_team_scores = bool(home and away and home.value_number is not None and away.value_number is not None)
        event_quotes = [q for q in quotes if q.event_key == event_key]
        latest_quotes = {}
        for quote in event_quotes:
            if as_utc(quote.observed_at) >= as_utc(quote.event_start_at):
                continue
            key = (quote.market_type, quote.market_name, quote.selection, quote.line_value, quote.bookmaker)
            current = latest_quotes.get(key)
            if current is None or as_utc(quote.observed_at) > as_utc(current.observed_at):
                latest_quotes[key] = quote

        for quote in latest_quotes.values():
            market = quote.market_type
            selection = (quote.selection or "").strip()
            selection_key = selection.casefold()
            if market == "player_prop":
                # Settle only against an event-linked, explicitly game-scoped player stat.
                # Season averages, career totals, and leaderboard rows are never valid substitutes.
                if quote.line_value is None:
                    player_props_skipped_missing_line += 1
                    continue
                market_label = (quote.market_name or "").casefold()
                direction_match = re.search(r"\b(over|under)\b", selection, re.IGNORECASE)
                if direction_match is None:
                    direction_match = re.search(r"\b(over|under)\b", market_label, re.IGNORECASE)
                player_identity_text = (quote.market_name or "") + " " + selection
                if not direction_match:
                    player_props_skipped_missing_direction += 1
                    continue
                metric_aliases = {
                    "points": {"points", "player_points", "points_scored"},
                    "rebounds": {"rebounds", "player_rebounds", "total_rebounds"},
                    "assists": {"assists", "player_assists"},
                    "three_pointers_made": {"three_pointers_made", "threes_made", "three_pointers", "3pm"},
                    "steals": {"steals", "player_steals"},
                    "blocks": {"blocks", "player_blocks"},
                    "strikeouts": {"strikeouts", "pitcher_strikeouts", "ks"},
                    "hits": {"hits", "player_hits"},
                    "total_bases": {"total_bases", "tb"},
                    "goals": {"goals", "player_goals"},
                    "shots": {"shots", "shots_on_goal", "sog"},
                    "saves": {"saves", "goalie_saves"},
                    "runs": {"runs", "player_runs"},
                    "runs_batted_in": {"runs_batted_in", "rbi", "rbis"},
                    "home_runs": {"home_runs", "homeruns", "hr"},
                    "stolen_bases": {"stolen_bases", "steals_bases"},
                    "walks": {"walks", "bases_on_balls", "bb"},
                    "earned_runs": {"earned_runs", "er"},
                    "passing_yards": {"passing_yards", "pass_yards"},
                    "rushing_yards": {"rushing_yards", "rush_yards"},
                    "receiving_yards": {"receiving_yards", "rec_yards"},
                    "receptions": {"receptions", "catches"},
                    "touchdowns": {"touchdowns", "tds", "total_touchdowns"},
                    "completions": {"completions", "passes_completed"},
                    "interceptions": {"interceptions", "passes_intercepted"},
                }
                # Combo props cannot be settled from a single component stat.
                if re.search(r"[+&/]|\b(?:and|combined|combo)\b", market_label):
                    player_props_skipped_unknown_market += 1
                    continue
                market_metric = None
                label_patterns = {
                    "points": r"\bpoints?\b", "rebounds": r"\brebounds?\b",
                    "assists": r"\bassists?\b",
                    "three_pointers_made": r"\b(?:3pm|three[- ]pointers? made|threes made)\b",
                    "steals": r"\bsteals?\b", "blocks": r"\bblocks?\b",
                    "strikeouts": r"\b(?:strikeouts?|pitcher ks|ks)\b",
                    "hits": r"\bhits?\b", "total_bases": r"\btotal bases?\b",
                    "goals": r"\bgoals?\b", "shots": r"\b(?:shots?|shots on goal|sog)\b",
                    "saves": r"\bsaves?\b",
                    "runs_batted_in": r"\b(?:runs batted in|rbi|rbis)\b",
                    "home_runs": r"\b(?:home runs?|homeruns?|hrs?)\b",
                    "stolen_bases": r"\b(?:stolen bases?|sb)\b",
                    "earned_runs": r"\b(?:earned runs?|ers?)\b",
                    "runs": r"\b(?:player runs?|runs scored)\b",
                    "walks": r"\b(?:walks?|bases on balls|bbs?)\b",
                    "passing_yards": r"\b(?:passing|pass) yards?\b",
                    "rushing_yards": r"\b(?:rushing|rush) yards?\b",
                    "receiving_yards": r"\b(?:receiving|rec) yards?\b",
                    "receptions": r"\b(?:receptions?|catches)\b",
                    "touchdowns": r"\b(?:touchdowns?|tds?)\b",
                    "completions": r"\b(?:pass completions?|completions?)\b",
                    "interceptions": r"\b(?:interceptions?|ints?)\b",
                }
                for candidate, pattern in label_patterns.items():
                    if re.search(pattern, market_label):
                        market_metric = candidate
                        break
                if market_metric is None:
                    player_props_skipped_unknown_market += 1
                    continue
                latest_player_stats = {}
                for stat in event_player_stats.get(event_key, []):
                    context = stat.context or {}
                    stat_scope = str(context.get("stat_scope") or "").casefold()
                    if not (context.get("game_stat") is True or stat_scope in {"game", "single_game", "box_score", "game_log"}):
                        continue
                    stat_metric = (stat.metric or "").strip().casefold()
                    if stat_metric not in metric_aliases[market_metric] or stat.value_number is None:
                        continue
                    if as_utc(stat.observed_at) < as_utc(quote.event_start_at):
                        continue
                    key = (stat.entity_id, stat_metric)
                    current = latest_player_stats.get(key)
                    if current is None or as_utc(stat.observed_at) > as_utc(current.observed_at):
                        latest_player_stats[key] = stat
                eligible_stats = []
                for stat in latest_player_stats.values():
                    player_name = (stat.entity_name or "").strip()
                    if player_name and re.search(r"(?<![a-z0-9])" + re.escape(player_name) + r"(?![a-z0-9])", player_identity_text, re.IGNORECASE):
                        eligible_stats.append(stat)
                # Ambiguous/missing player identity or stat means no settlement, never a guessed result.
                if len(eligible_stats) != 1:
                    player_props_skipped_missing_or_ambiguous_stat += 1
                    continue
                actual = eligible_stats[0].value_number
                direction = direction_match.group(1).casefold()
                margin = actual - quote.line_value
                result = "push" if margin == 0 else "win" if ((direction == "over" and margin > 0) or (direction == "under" and margin < 0)) else "loss"
                duplicate = db.execute(select(HistoricalMarketOutcome.id).where(
                    HistoricalMarketOutcome.event_key == quote.event_key,
                    HistoricalMarketOutcome.market_type == quote.market_type,
                    HistoricalMarketOutcome.market_name == quote.market_name,
                    HistoricalMarketOutcome.selection == quote.selection,
                    HistoricalMarketOutcome.line_value == quote.line_value,
                    HistoricalMarketOutcome.bookmaker == quote.bookmaker,
                    HistoricalMarketOutcome.price_basis == "latest_pre_event_snapshot",
                ).limit(1)).first()
                if not duplicate:
                    db.add(HistoricalMarketOutcome(
                        event_key=quote.event_key, sport=quote.sport, league=quote.league or "",
                        event_start_at=quote.event_start_at, market_type=quote.market_type,
                        market_name=quote.market_name, selection=quote.selection,
                        line_value=quote.line_value, odds_american=quote.odds_american,
                        result=result, bookmaker=quote.bookmaker, is_closing_line=False,
                        price_basis="latest_pre_event_snapshot",
                    ))
                    outcomes_created += 1
                    player_props_settled += 1
                continue
            if not has_team_scores:
                continue
            home_keys = {str(home.entity_id).casefold(), str(home.entity_name).casefold()}
            away_keys = {str(away.entity_id).casefold(), str(away.entity_name).casefold()}
            home_keys.update({str((home.context or {}).get("team_abbreviation") or "").casefold()})
            away_keys.update({str((away.context or {}).get("team_abbreviation") or "").casefold()})
            if market == "moneyline":
                is_tied = home.value_number == away.value_number
                is_three_way_soccer = quote.sport == "soccer"
                if selection_key in home_keys:
                    if home.value_number > away.value_number:
                        result = "win"
                    elif is_tied and not is_three_way_soccer:
                        result = "push"
                    else:
                        result = "loss"
                elif selection_key in away_keys:
                    if away.value_number > home.value_number:
                        result = "win"
                    elif is_tied and not is_three_way_soccer:
                        result = "push"
                    else:
                        result = "loss"
                elif selection_key in {"draw", "tie"}:
                    # In three-way soccer moneylines, a draw is its own outcome, not a push.
                    result = "win" if is_tied else "loss"
                else:
                    continue
            elif market == "spread":
                if quote.line_value is None:
                    continue
                if selection_key in home_keys:
                    margin = home.value_number + quote.line_value - away.value_number
                elif selection_key in away_keys:
                    margin = away.value_number + quote.line_value - home.value_number
                else:
                    continue
                result = "win" if margin > 0 else "loss" if margin < 0 else "push"
            elif market == "total":
                if quote.line_value is None or selection_key not in {"over", "under"}:
                    continue
                total_score = home.value_number + away.value_number
                margin = total_score - quote.line_value
                if margin == 0:
                    result = "push"
                elif (selection_key == "over" and margin > 0) or (selection_key == "under" and margin < 0):
                    result = "win"
                else:
                    result = "loss"
            else:
                # Player props require player-level final statistics; never infer them from team scores.
                continue

            duplicate = db.execute(select(HistoricalMarketOutcome.id).where(
                HistoricalMarketOutcome.event_key == quote.event_key,
                HistoricalMarketOutcome.market_type == quote.market_type,
                HistoricalMarketOutcome.market_name == quote.market_name,
                HistoricalMarketOutcome.selection == quote.selection,
                HistoricalMarketOutcome.line_value == quote.line_value,
                HistoricalMarketOutcome.bookmaker == quote.bookmaker,
                HistoricalMarketOutcome.price_basis == "latest_pre_event_snapshot",
            ).limit(1)).first()
            if duplicate:
                continue
            db.add(HistoricalMarketOutcome(
                event_key=quote.event_key, sport=quote.sport, league=quote.league or "",
                event_start_at=quote.event_start_at, market_type=quote.market_type,
                market_name=quote.market_name, selection=quote.selection,
                line_value=quote.line_value, odds_american=quote.odds_american,
                result=result, bookmaker=quote.bookmaker, is_closing_line=False,
                price_basis="latest_pre_event_snapshot",
            ))
            outcomes_created += 1
        processed_events.add(event_key)

    db.commit()
    return {
        "events_checked": len(processed_events), "outcomes_created": outcomes_created,
        "skipped_unsettled": skipped_unsettled, "skipped_without_scores": sum(1 for event_key in processed_events if not (event_parts.get(event_key, {}).get("home_score") and event_parts.get(event_key, {}).get("away_score"))),
        "player_props_settled_from_game_stats": player_props_settled,
        "player_props_skipped_missing_line": player_props_skipped_missing_line,
        "player_props_skipped_missing_direction": player_props_skipped_missing_direction,
        "player_props_skipped_unknown_market": player_props_skipped_unknown_market,
        "player_props_skipped_missing_or_ambiguous_stat": player_props_skipped_missing_or_ambiguous_stat,
        "price_basis": "latest_pre_event_snapshot",
        "note": "These are the latest stored prices observed before event start, not verified sportsbook closing lines. Player props settle only when a unique player match and an explicitly game-scoped final stat are present; season averages and ambiguous matches are skipped. Exact-closing-line reports remain separate.",
    }


@app.get("/api/backtest/league-edge-scan")
def scan_historical_league_edges(
    sport: str | None = None,
    market_type: str | None = Query(default=None, pattern="^(moneyline|spread|total|player_prop)$"),
    player_query: str | None = Query(default=None, min_length=2, max_length=100),
    start_date: date | None = None,
    end_date: date | None = None,
    min_bets: int = Query(default=100, ge=10, le=10000),
    include_pre_event_snapshots: bool = False,
    stake: float = Query(default=10.0, gt=0, le=10000),
    db: Session = Depends(get_db),
):
    """Screen segments using an early training window and a later chronological holdout."""
    query = select(HistoricalMarketOutcome).where(
        HistoricalMarketOutcome.is_closing_line.is_(True)
        | ((HistoricalMarketOutcome.price_basis == "latest_pre_event_snapshot") if include_pre_event_snapshots else False)
    )
    if sport:
        query = query.where(HistoricalMarketOutcome.sport == sport.strip().lower())
    if market_type:
        query = query.where(HistoricalMarketOutcome.market_type == market_type)
    if player_query:
        if market_type not in (None, "player_prop"):
            raise HTTPException(status_code=422, detail="Player name filtering is only valid for player_prop markets.")
        query = query.where(
            HistoricalMarketOutcome.market_type == "player_prop",
            or_(
                HistoricalMarketOutcome.selection.ilike(f"%{player_query.strip()}%"),
                HistoricalMarketOutcome.market_name.ilike(f"%{player_query.strip()}%"),
            ),
        )
    if start_date:
        query = query.where(HistoricalMarketOutcome.event_start_at >= datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc))
    if end_date:
        query = query.where(HistoricalMarketOutcome.event_start_at < datetime.combine(end_date + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc))
    rows = db.execute(query.order_by(HistoricalMarketOutcome.event_start_at.asc())).scalars().all()
    grouped = {}
    for row in rows:
        # Never pool opposite sides or different handicap/total/prop lines:
        # doing so can manufacture a profitable-looking segment from unlike bets.
        key = (
            row.sport, row.league or "Unspecified", row.market_type,
            row.market_name, row.selection, row.line_value,
            row.bookmaker or "Unspecified",
        )
        grouped.setdefault(key, []).append(row)

    def summarize(items):
        wins = sum(1 for row in items if row.result == "win")
        losses = sum(1 for row in items if row.result == "loss")
        pushes = sum(1 for row in items if row.result == "push")
        settled = wins + losses
        risked = 0.0
        net = 0.0
        for row in items:
            if row.result == "push":
                continue
            risked += stake
            if row.result == "win":
                net += stake * (decimal_odds(row.odds_american) - 1)
            elif row.result == "loss":
                net -= stake
        low, high = wilson_interval_percent(wins, losses)
        return {
            "bets_tested": len(items), "settled_bets": settled, "wins": wins, "losses": losses, "pushes": pushes,
            "win_rate_percent": round(wins / settled * 100, 2) if settled else 0.0,
            "win_rate_95_ci_low_percent": low, "win_rate_95_ci_high_percent": high,
            "net_profit": round(net, 2), "roi_percent": round(net / risked * 100, 2) if risked else 0.0,
            # American odds are nonlinear, so averaging their signed values is
            # misleading. Report average decimal payout and mean raw implied chance.
            "average_decimal_odds": round(sum(decimal_odds(row.odds_american) for row in items) / len(items), 4) if items else None,
            "average_implied_probability_percent": round(sum(
                (100 / (row.odds_american + 100)) if row.odds_american > 0
                else (abs(row.odds_american) / (abs(row.odds_american) + 100))
                for row in items
            ) / len(items) * 100, 2) if items else None,
            "first_event": min((as_utc(row.event_start_at) for row in items), default=None).isoformat() if items else None,
            "last_event": max((as_utc(row.event_start_at) for row in items), default=None).isoformat() if items else None,
        }

    reports = []
    for key, items in grouped.items():
        items.sort(key=lambda row: (as_utc(row.event_start_at), row.event_key, row.selection))
        # Split by unique events, not individual selection rows. Otherwise two
        # sides/markets from one game can land on opposite sides of the holdout.
        event_order = list(dict.fromkeys(row.event_key for row in items))
        split_at = int(len(event_order) * 0.70)
        training_event_keys = set(event_order[:split_at])
        training = [row for row in items if row.event_key in training_event_keys]
        holdout = [row for row in items if row.event_key not in training_event_keys]
        full_stats = summarize(items)
        training_stats, holdout_stats = summarize(training), summarize(holdout)
        full_event_count = len(event_order)
        training_event_count = len(training_event_keys)
        holdout_event_count = len(event_order) - training_event_count
        holdout_minimum = max(10, math.ceil(min_bets * 0.30))
        full_settled, holdout_settled = full_stats["settled_bets"], holdout_stats["settled_bets"]
        # Multiple selections from one game are correlated; use unique event
        # counts for sample gates rather than inflating confidence with rows.
        holdout_gate = holdout_event_count >= holdout_minimum
        positive_holdout = holdout_gate and holdout_stats["roi_percent"] > 0
        validation_status = (
            "insufficient_holdout_sample" if not holdout_gate
            else "positive_holdout_needs_replication" if positive_holdout
            else "failed_holdout"
        )
        reports.append({
            "sport": key[0], "league": key[1], "market_type": key[2],
            "market_name": key[3], "selection": key[4], "line_value": key[5],
            "bookmaker": key[6], **full_stats,
            "unique_events_tested": full_event_count,
            "training_unique_events": training_event_count,
            "holdout_unique_events": holdout_event_count,
            "sample_gate_passed": full_event_count >= min_bets,
            "screening_status": "minimum_sample_met" if full_event_count >= min_bets else "too_few_events",
            "training": training_stats, "holdout": holdout_stats,
            "holdout_minimum_unique_events": holdout_minimum,
            "holdout_gate_passed": holdout_gate,
            "validation_status": validation_status,
            "candidate_for_replication": full_event_count >= min_bets and positive_holdout,
            "split_method": "Chronological unique-event split: oldest 70% training, newest 30% untouched holdout",
        })
    # Rank discovery candidates using training-period evidence only.
    # Holdout results remain visible for validation, but must never determine
    # ordering or make a strategy look like it was discovered in-sample.
    reports.sort(key=lambda item: (
        item["training"]["roi_percent"],
        item["training"]["settled_bets"],
        item["training_unique_events"],
        item["sample_gate_passed"],
        item["training"]["win_rate_percent"],
    ), reverse=True)
    return {
        "closing_line_rows_scanned": sum(1 for row in rows if row.is_closing_line),
        "pre_event_snapshot_rows_scanned": sum(1 for row in rows if row.price_basis == "latest_pre_event_snapshot"),
        "price_basis_filter": "verified_closing_and_pre_event_proxy" if include_pre_event_snapshots else "verified_closing_lines_only",
        "segments_found": len(reports),
        "minimum_unique_events": min_bets, "flat_stake": stake,
        "player_query": player_query.strip() if player_query else None,
        "training_fraction": 0.70, "holdout_fraction": 0.30, "segments": reports,
        "warning": "The newest 30% is held out chronologically and is not used to rank training-period discovery. Positive holdout ROI is only a candidate for replication, not proof of an edge. This screen does not correct for multiple comparisons, survivorship, stale prices, market limits, or data-source bias. Validate on a later untouched period and compare against a vig-aware baseline.",
    }


@app.get("/api/backtest/moneyline-parlays", response_model=BacktestSummary)
def backtest_moneyline_parlays(
    category: str = Query(pattern="^(favorites|underdogs)$"),
    legs: int = Query(ge=1, le=10),
    start_date: date = Query(...),
    end_date: date = Query(...),
    sport: str | None = None,
    stake: float = Query(default=10.0, gt=0, le=100000),
    db: Session = Depends(get_db),
):
    if category == "underdogs" and legs > 3:
        raise HTTPException(status_code=400, detail="Underdog parlays are limited to 3 legs.")
    if end_date < start_date:
        raise HTTPException(status_code=400, detail="End date must be on or after start date.")
    statement = select(HistoricalMoneylineOutcome).where(
        HistoricalMoneylineOutcome.is_closing_line.is_(True),
        HistoricalMoneylineOutcome.event_start_at >= datetime.combine(start_date, datetime.min.time()).replace(tzinfo=timezone.utc),
        HistoricalMoneylineOutcome.event_start_at < datetime.combine(end_date.fromordinal(end_date.toordinal() + 1), datetime.min.time()).replace(tzinfo=timezone.utc),
    )
    if sport:
        statement = statement.where(HistoricalMoneylineOutcome.sport == sport)
    rows = list(db.scalars(statement.order_by(HistoricalMoneylineOutcome.event_start_at, HistoricalMoneylineOutcome.event_key)).all())
    grouped = {}
    skipped_unknown_bookmaker = 0
    for row in rows:
        # A parlay must use one identifiable sportsbook. Blank bookmaker names
        # cannot establish that the legs were available from the same operator.
        if not row.bookmaker or not row.bookmaker.strip():
            skipped_unknown_bookmaker += 1
            continue
        if category == "favorites" and row.odds_american >= 0:
            continue
        if category == "underdogs" and row.odds_american <= 0:
            continue
        grouped.setdefault((row.event_start_at.date(), row.bookmaker.strip()), []).append(row)

    tested = wins = losses = pushes = 0
    total_staked = net_profit = 0.0
    truncated = False
    max_combinations = 50000
    for event_day_and_bookmaker in sorted(grouped):
        candidates = grouped[event_day_and_bookmaker]
        for combo_rows in combinations(candidates, legs):
            if len({row.event_key for row in combo_rows}) != legs:
                continue
            if tested >= max_combinations:
                truncated = True
                break
            tested += 1
            if any(row.result == "loss" for row in combo_rows):
                losses += 1
                total_staked += stake
                net_profit -= stake
                continue
            winning_legs = [row for row in combo_rows if row.result == "win"]
            if not winning_legs:
                pushes += 1
                continue
            combined = combined_american_odds(winning_legs)
            profit = stake * (combined / 100 if combined > 0 else 100 / abs(combined))
            wins += 1
            total_staked += stake
            net_profit += profit
        if truncated:
            break

    decided = wins + losses
    roi = net_profit / total_staked * 100 if total_staked else 0.0
    return {
        "category": category,
        "legs": legs,
        "sport": sport,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "combinations_tested": tested,
        "wins": wins,
        "losses": losses,
        "pushes": pushes,
        "win_rate_percent": round(wins / decided * 100, 2) if decided else 0.0,
        "stake_per_parlay": stake,
        "total_staked": round(total_staked, 2),
        "net_profit": round(net_profit, 2),
        "roi_percent": round(roi, 2),
        "synchronized_odds_verified": False,
        "rows_skipped_unknown_bookmaker": skipped_unknown_bookmaker,
        "data_note": (
            "Scenario analysis from historical closing-line outcomes, not verified executable parlay history. "
            "The imported records do not retain quote-capture timestamps, so simultaneous availability of every leg at that sportsbook cannot be confirmed. "
            + (f" Skipped {skipped_unknown_bookmaker} rows without an identifiable sportsbook." if skipped_unknown_bookmaker else "")
            + (" Calculation stopped at 50,000 combinations." if truncated else " All qualifying combinations in the imported dataset were evaluated.")
            + " Results depend on imported coverage and odds quality; they are not a prediction of future performance."
        ),
    }


@app.post("/api/backtest/markets/import", status_code=status.HTTP_201_CREATED)
def import_historical_markets(
    payload: HistoricalMarketImport,
    x_import_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    expected_key = os.getenv("HISTORICAL_IMPORT_KEY")
    if not expected_key:
        raise HTTPException(status_code=503, detail="Historical data import is not configured.")
    if not x_import_key or not secrets.compare_digest(x_import_key, expected_key):
        raise HTTPException(status_code=401, detail="A valid historical import key is required.")
    existing = set(db.execute(select(
        HistoricalMarketOutcome.event_key, HistoricalMarketOutcome.market_type,
        HistoricalMarketOutcome.market_name, HistoricalMarketOutcome.selection,
        HistoricalMarketOutcome.line_value, HistoricalMarketOutcome.bookmaker,
        HistoricalMarketOutcome.is_closing_line,
    )).all())
    seen = set(existing)
    records = []
    skipped = 0
    for row in payload.outcomes:
        key = (row.event_key.strip(), row.market_type, row.market_name.strip(),
               row.selection.strip(), row.line_value, row.bookmaker.strip(), row.is_closing_line)
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        records.append(HistoricalMarketOutcome(
            event_key=key[0], sport=row.sport.strip(), league=row.league.strip(),
            event_start_at=row.event_start_at, market_type=key[1], market_name=key[2],
            selection=key[3], line_value=key[4], odds_american=row.odds_american,
            result=row.result, bookmaker=key[5], is_closing_line=key[6],
        ))
    db.add_all(records)
    db.commit()
    return {"imported": len(records), "skipped_duplicates": skipped}


@app.get("/api/backtest/straight-bets", response_model=StraightBacktestSummary)
def backtest_straight_bets(
    start_date: date = Query(...),
    end_date: date = Query(...),
    market_type: str | None = Query(default=None, pattern="^(moneyline|spread|total|player_prop)$"),
    sport: str | None = None,
    league: str | None = None,
    bookmaker: str | None = None,
    market_name: str | None = None,
    stake: float = Query(default=10.0, gt=0, le=100000),
    db: Session = Depends(get_db),
):
    if end_date < start_date:
        raise HTTPException(status_code=400, detail="End date must be on or after start date.")
    start = datetime.combine(start_date, datetime.min.time()).replace(tzinfo=timezone.utc)
    end = datetime.combine(end_date.fromordinal(end_date.toordinal() + 1), datetime.min.time()).replace(tzinfo=timezone.utc)
    statement = select(HistoricalMarketOutcome).where(
        HistoricalMarketOutcome.is_closing_line.is_(True),
        HistoricalMarketOutcome.event_start_at >= start,
        HistoricalMarketOutcome.event_start_at < end,
    )
    if market_type:
        statement = statement.where(HistoricalMarketOutcome.market_type == market_type)
    if sport:
        statement = statement.where(HistoricalMarketOutcome.sport == sport)
    if league:
        statement = statement.where(HistoricalMarketOutcome.league == league)
    if bookmaker:
        statement = statement.where(HistoricalMarketOutcome.bookmaker == bookmaker)
    if market_name:
        statement = statement.where(HistoricalMarketOutcome.market_name == market_name)
    rows = list(db.scalars(statement).all())
    wins = sum(row.result == "win" for row in rows)
    losses = sum(row.result == "loss" for row in rows)
    pushes = sum(row.result == "push" for row in rows)
    decided = wins + losses
    total_staked = decided * stake
    net_profit = 0.0
    odds_bands = [
        ("-100000 to -301", lambda odds: odds <= -301),
        ("-300 to -201", lambda odds: -300 <= odds <= -201),
        ("-200 to -151", lambda odds: -200 <= odds <= -151),
        ("-150 to -101", lambda odds: -150 <= odds <= -101),
        ("Even money (-100 / +100)", lambda odds: odds in (-100, 100)),
        ("+101 to +149", lambda odds: 101 <= odds <= 149),
        ("+150 to +199", lambda odds: 150 <= odds <= 199),
        ("+200 to +299", lambda odds: 200 <= odds <= 299),
        ("+300 and longer", lambda odds: odds >= 300),
    ]
    odds_band_breakdown = []
    for row in rows:
        if row.result == "win":
            net_profit += stake * (row.odds_american / 100 if row.odds_american > 0 else 100 / abs(row.odds_american))
        elif row.result == "loss":
            net_profit -= stake

    def grouped_summary(attribute: str):
        grouped = {}
        for row in rows:
            name = getattr(row, attribute) or "Unspecified"
            grouped.setdefault(name, []).append(row)
        summaries = []
        for name, group_rows in grouped.items():
            group_wins = sum(item.result == "win" for item in group_rows)
            group_losses = sum(item.result == "loss" for item in group_rows)
            group_pushes = sum(item.result == "push" for item in group_rows)
            group_decided = group_wins + group_losses
            group_profit = sum(
                stake * (item.odds_american / 100 if item.odds_american > 0 else 100 / abs(item.odds_american))
                if item.result == "win" else (-stake if item.result == "loss" else 0)
                for item in group_rows
            )
            summaries.append({
                "name": name,
                "bets_tested": len(group_rows),
                "wins": group_wins,
                "losses": group_losses,
                "pushes": group_pushes,
                "win_rate_percent": round(group_wins / group_decided * 100, 2) if group_decided else 0.0,
                "net_profit": round(group_profit, 2),
                "roi_percent": round(group_profit / (group_decided * stake) * 100, 2) if group_decided else 0.0,
            })
        return sorted(summaries, key=lambda item: (-item["bets_tested"], item["name"].lower()))
    for label, matches in odds_bands:
        band_rows = [row for row in rows if matches(row.odds_american)]
        band_wins = sum(row.result == "win" for row in band_rows)
        band_losses = sum(row.result == "loss" for row in band_rows)
        band_pushes = sum(row.result == "push" for row in band_rows)
        band_decided = band_wins + band_losses
        band_profit = sum(
            stake * (row.odds_american / 100 if row.odds_american > 0 else 100 / abs(row.odds_american))
            if row.result == "win" else (-stake if row.result == "loss" else 0)
            for row in band_rows
        )
        odds_band_breakdown.append({
            "odds_band": label, "bets_tested": len(band_rows),
            "wins": band_wins, "losses": band_losses, "pushes": band_pushes,
            "win_rate_percent": round(band_wins / band_decided * 100, 2) if band_decided else 0.0,
            "net_profit": round(band_profit, 2),
            "roi_percent": round(band_profit / (band_decided * stake) * 100, 2) if band_decided else 0.0,
        })
    return {
        "market_type": market_type, "sport": sport, "league": league,
        "bookmaker": bookmaker, "market_name": market_name,
        "start_date": start_date.isoformat(), "end_date": end_date.isoformat(),
        "bets_tested": len(rows),
        "unique_events_tested": len({row.event_key for row in rows}),
        "wins": wins, "losses": losses, "pushes": pushes,
        "win_rate_percent": round(wins / decided * 100, 2) if decided else 0.0,
        "win_rate_95_ci_low_percent": wilson_interval_percent(wins, losses)[0],
        "win_rate_95_ci_high_percent": wilson_interval_percent(wins, losses)[1],
        "total_staked": round(total_staked, 2), "net_profit": round(net_profit, 2),
        "roi_percent": round(net_profit / total_staked * 100, 2) if total_staked else 0.0,
        "odds_band_breakdown": odds_band_breakdown,
        "sport_breakdown": grouped_summary("sport"),
        "league_breakdown": grouped_summary("league"),
        "market_breakdown": grouped_summary("market_type"),
        "bookmaker_breakdown": grouped_summary("bookmaker"),
        "tier_stake_breakdown": [
            {
                "tier": tier,
                "stake_per_bet": tier_stake,
                "total_staked": round(decided * tier_stake, 2),
                "net_profit": round(sum(
                    tier_stake * (row.odds_american / 100 if row.odds_american > 0 else 100 / abs(row.odds_american))
                    if row.result == "win" else (-tier_stake if row.result == "loss" else 0)
                    for row in rows
                ), 2),
                "roi_percent": round(
                    sum(
                        tier_stake * (row.odds_american / 100 if row.odds_american > 0 else 100 / abs(row.odds_american))
                        if row.result == "win" else (-tier_stake if row.result == "loss" else 0)
                        for row in rows
                    ) / (decided * tier_stake) * 100, 2
                ) if decided else 0.0,
                "win_rate_percent": round(wins / decided * 100, 2) if decided else 0.0,
            }
            for tier, tier_stake in STAKE_BY_TIER.items()
        ],
        "data_note": "Historical closing-line straight-bet quote records only. Bets tested counts bookmaker/selection records, while unique_events_tested counts distinct games. Multiple books or opposing selections from one game are not independent observations, so the displayed Wilson interval is quote-level and may overstate statistical certainty. Both sides are imported as separate selections; spreads, totals, moneylines and player props are analyzed independently. Results depend on imported data coverage and are not a prediction of future performance.",
    }
