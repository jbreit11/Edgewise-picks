from datetime import datetime, timedelta, timezone
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models import HistoricalMarketOutcome
from app import main as main_module
from app import data_sources

test_engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
Base.metadata.create_all(bind=test_engine)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = override_get_db
client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_database():
    Base.metadata.drop_all(bind=test_engine)
    Base.metadata.create_all(bind=test_engine)
    yield


def future_time(hours=2):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def past_time(minutes=1):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def sample_pick(**overrides):
    data = {
        "event": "Home vs Away",
        "sport": "Basketball",
        "market": "Moneyline",
        "selection": "Home",
        "odds_american": -110,
        "tier": "Strong",
        "event_start_at": future_time(),
    }
    data.update(overrides)
    return data


def sample_leg(event, odds, hours=2):
    return {
        "event": event,
        "sport": "Basketball",
        "selection": f"{event} to win",
        "odds_american": odds,
        "event_start_at": future_time(hours),
    }


def test_settle_market_history_uses_latest_pregame_snapshot_and_keeps_it_out_of_verified_closing_scan(monkeypatch):
    from app.models import DataObservation, HistoricalMarketOutcome, MarketOddsSnapshot
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    start = datetime.now(timezone.utc) - timedelta(days=2)
    db = TestingSessionLocal()
    event_key = "espn:nfl:test-settle"
    db.add_all([
        MarketOddsSnapshot(
            event_key=event_key, sport="nfl", league="NFL", event_start_at=start,
            market_type="moneyline", market_name="Moneyline", selection="GB",
            line_value=None, odds_american=120, bookmaker="TestBook",
            source="test", source_record_id="old-price", snapshot_type="update",
            observed_at=start - timedelta(hours=5),
        ),
        MarketOddsSnapshot(
            event_key=event_key, sport="nfl", league="NFL", event_start_at=start,
            market_type="moneyline", market_name="Moneyline", selection="GB",
            line_value=None, odds_american=110, bookmaker="TestBook",
            source="test", source_record_id="latest-price", snapshot_type="update",
            observed_at=start - timedelta(hours=1),
        ),
        DataObservation(
            sport="nfl", league="NFL", event_key=event_key, event_start_at=start,
            entity_type="event", entity_id="test-settle", entity_name="GB vs CHI",
            metric="game_status", value_text="Final", source="test",
            source_record_id="settle-status", observed_at=start + timedelta(hours=4), context={},
        ),
        DataObservation(
            sport="nfl", league="NFL", event_key=event_key, event_start_at=start,
            entity_type="team", entity_id="GB", entity_name="Green Bay",
            metric="home_score", value_number=24, source="test",
            source_record_id="settle-home", observed_at=start + timedelta(hours=4),
            context={"team_abbreviation": "GB"},
        ),
        DataObservation(
            sport="nfl", league="NFL", event_key=event_key, event_start_at=start,
            entity_type="team", entity_id="CHI", entity_name="Chicago",
            metric="away_score", value_number=17, source="test",
            source_record_id="settle-away", observed_at=start + timedelta(hours=4),
            context={"team_abbreviation": "CHI"},
        ),
    ])
    db.commit()
    db.close()

    headers = {"X-Import-Key": "edgewise-test-key"}
    settled = client.post("/api/data/settle-market-history", headers=headers)
    assert settled.status_code == 200
    assert settled.json()["outcomes_created"] == 1
    assert settled.json()["price_basis"] == "latest_pre_event_snapshot"

    db = TestingSessionLocal()
    outcome = db.query(HistoricalMarketOutcome).one()
    assert outcome.odds_american == 110
    assert outcome.result == "win"
    assert outcome.is_closing_line is False
    assert outcome.price_basis == "latest_pre_event_snapshot"
    db.close()

    strict_scan = client.get("/api/backtest/league-edge-scan", params={"sport": "nfl", "min_bets": 10})
    proxy_scan = client.get("/api/backtest/league-edge-scan", params={
        "sport": "nfl", "min_bets": 10, "include_pre_event_snapshots": True,
    })
    assert strict_scan.json()["pre_event_snapshot_rows_scanned"] == 0
    assert proxy_scan.json()["pre_event_snapshot_rows_scanned"] == 1
    assert proxy_scan.json()["price_basis_filter"] == "verified_closing_and_pre_event_proxy"

    rerun = client.post("/api/data/settle-market-history", headers=headers)
    assert rerun.status_code == 200
    assert rerun.json()["outcomes_created"] == 0


def test_settle_market_history_requires_import_secret(monkeypatch):
    monkeypatch.delenv("HISTORICAL_IMPORT_KEY", raising=False)
    response = client.post("/api/data/settle-market-history")
    assert response.status_code == 503


def test_health_check():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_create_pick_uses_fixed_tier_stake():
    response = client.post("/api/picks", json=sample_pick())
    assert response.status_code == 201
    assert response.json()["stake"] == 20.0
    assert response.json()["result"] == "pending"


def test_rejects_pick_after_event_start():
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    response = client.post("/api/picks", json=sample_pick(event_start_at=past))
    assert response.status_code == 400


def test_rejects_invalid_american_odds():
    response = client.post("/api/picks", json=sample_pick(odds_american=0))
    assert response.status_code == 422


def test_cannot_settle_before_event_start_or_twice():
    response = client.post("/api/picks", json=sample_pick())
    pick_id = response.json()["id"]
    early = client.post(f"/api/picks/{pick_id}/settle", json={"result": "win"})
    assert early.status_code == 400

    from app.models import Pick
    db = TestingSessionLocal()
    pick = db.get(Pick, pick_id)
    pick.event_start_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    db.close()

    settled = client.post(f"/api/picks/{pick_id}/settle", json={"result": "win"})
    assert settled.status_code == 200
    duplicate = client.post(f"/api/picks/{pick_id}/settle", json={"result": "loss"})
    assert duplicate.status_code == 409


def test_create_favorites_parlay_supports_heavy_favorites_and_calculates_odds():
    payload = {
        "category": "favorites",
        "stake": 10,
        "legs": [sample_leg("Huge favorite", -5000), sample_leg("Favorite", -200)],
    }
    response = client.post("/api/parlays/moneyline", json=payload)
    assert response.status_code == 201
    data = response.json()
    assert data["category"] == "favorites"
    assert data["stake"] == 10
    assert data["combined_odds_american"] < 0
    assert len(data["legs"]) == 2
    assert client.get("/api/parlays/moneyline").json()[0]["id"] == data["id"]


def test_create_underdog_parlay_supports_up_to_three_legs():
    payload = {
        "category": "underdogs",
        "stake": 5,
        "legs": [
            sample_leg("Dog A", 150),
            sample_leg("Dog B", 200),
            sample_leg("Dog C", 300),
        ],
    }
    response = client.post("/api/parlays/moneyline", json=payload)
    assert response.status_code == 201
    assert response.json()["combined_odds_american"] > 0
    assert len(response.json()["legs"]) == 3


def test_parlay_category_rejects_wrong_leg_count_and_wrong_odds_type():
    too_many = {
        "category": "underdogs",
        "stake": 10,
        "legs": [sample_leg(f"Dog {i}", 150) for i in range(4)],
    }
    assert client.post("/api/parlays/moneyline", json=too_many).status_code == 422

    wrong_type = {
        "category": "favorites",
        "stake": 10,
        "legs": [sample_leg("Not a favorite", 150)],
    }
    assert client.post("/api/parlays/moneyline", json=wrong_type).status_code == 422


def test_moneyline_parlay_rejects_timezone_naive_event_time():
    payload = {
        "category": "favorites",
        "stake": 10,
        "legs": [{
            "event": "Green Bay Packers vs Chicago Bears",
            "sport": "nfl",
            "selection": "Green Bay Packers",
            "odds_american": -150,
            "event_start_at": "2027-01-01T12:00:00",
        }],
    }
    response = client.post("/api/parlays/moneyline", json=payload)
    assert response.status_code == 422
    assert "timezone offset" in response.json()["detail"][0]["msg"]


def test_moneyline_parlay_rejects_two_correlated_legs_from_same_event():
    payload = {
        "category": "favorites",
        "stake": 10,
        "legs": [
            sample_leg("Green Bay Packers vs Chicago Bears", -150),
            sample_leg("  green bay packers VS chicago bears  ", -200, hours=2),
        ],
    }
    response = client.post("/api/parlays/moneyline", json=payload)
    assert response.status_code == 422
    assert "one leg per event" in response.json()["detail"][0]["msg"]


def test_parlay_rejects_leg_that_has_already_started():
    payload = {
        "category": "favorites",
        "stake": 10,
        "legs": [sample_leg("Started game", -150, hours=-1)],
    }
    assert client.post("/api/parlays/moneyline", json=payload).status_code == 400


def test_parlay_settlement_waits_for_first_game_and_prevents_duplicate():
    response = client.post("/api/parlays/moneyline", json={
        "category": "favorites",
        "stake": 10,
        "legs": [sample_leg("Game A", -150), sample_leg("Game B", -200, hours=3)],
    })
    parlay_id = response.json()["id"]
    early = client.post(f"/api/parlays/moneyline/{parlay_id}/settle", json={"result": "win"})
    assert early.status_code == 400

    from app.models import MoneylineParlay
    db = TestingSessionLocal()
    parlay = db.get(MoneylineParlay, parlay_id)
    parlay.event_start_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    db.close()

    settled = client.post(f"/api/parlays/moneyline/{parlay_id}/settle", json={"result": "win"})
    assert settled.status_code == 200
    assert settled.json()["result"] == "win"
    duplicate = client.post(f"/api/parlays/moneyline/{parlay_id}/settle", json={"result": "loss"})
    assert duplicate.status_code == 409


def test_historical_import_requires_configured_secret(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    payload = {"outcomes": [{
        "event_key": "historic-1",
        "sport": "Basketball",
        "league": "Test League",
        "event_start_at": "2024-01-01T18:00:00Z",
        "selection": "Favorite A",
        "odds_american": -200,
        "result": "win",
        "bookmaker": "TestBook",
        "is_closing_line": True,
    }]}
    denied = client.post("/api/backtest/historical/import", json=payload)
    assert denied.status_code == 401
    accepted = client.post(
        "/api/backtest/historical/import",
        json=payload,
        headers={"X-Import-Key": "test-secret"},
    )
    assert accepted.status_code == 201
    assert accepted.json()["imported"] == 1


def test_historical_favorites_parlay_backtest_calculates_win_rate_and_roi(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    outcomes = []
    for event, odds, result in [
        ("game-a", -200, "win"),
        ("game-b", -150, "win"),
        ("game-c", -300, "loss"),
    ]:
        outcomes.append({
            "event_key": event,
            "sport": "Basketball",
            "league": "Test League",
            "event_start_at": "2024-01-01T18:00:00Z",
            "selection": event + " favorite",
            "odds_american": odds,
            "result": result,
            "bookmaker": "TestBook",
            "is_closing_line": True,
        })
    imported = client.post(
        "/api/backtest/historical/import",
        json={"outcomes": outcomes},
        headers={"X-Import-Key": "test-secret"},
    )
    assert imported.status_code == 201
    response = client.get(
        "/api/backtest/moneyline-parlays",
        params={
            "category": "favorites",
            "legs": 2,
            "start_date": "2024-01-01",
            "end_date": "2024-01-01",
            "sport": "Basketball",
            "stake": 10,
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["combinations_tested"] == 3
    assert data["wins"] == 1
    assert data["losses"] == 2
    assert data["win_rate_percent"] == 33.33
    assert data["total_staked"] == 30
    assert data["net_profit"] < 0


def test_parlay_backtest_labels_unsynchronized_quotes_and_skips_unknown_books(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = [
        {"event_key":"known-a","sport":"Basketball","league":"Test","event_start_at":"2024-08-01T18:00:00Z","selection":"A","odds_american":-150,"result":"win","bookmaker":"Book A","is_closing_line":True},
        {"event_key":"known-b","sport":"Basketball","league":"Test","event_start_at":"2024-08-01T19:00:00Z","selection":"B","odds_american":-160,"result":"win","bookmaker":"Book A","is_closing_line":True},
        {"event_key":"unknown-c","sport":"Basketball","league":"Test","event_start_at":"2024-08-01T20:00:00Z","selection":"C","odds_american":-170,"result":"win","bookmaker":"","is_closing_line":True},
    ]
    imported = client.post("/api/backtest/historical/import", json={"outcomes": rows},
        headers={"X-Import-Key":"test-secret"})
    assert imported.status_code == 201
    response = client.get("/api/backtest/moneyline-parlays", params={
        "category":"favorites","legs":2,"start_date":"2024-08-01","end_date":"2024-08-01","stake":10,
    })
    assert response.status_code == 200
    data = response.json()
    assert data["combinations_tested"] == 1
    assert data["rows_skipped_unknown_bookmaker"] == 1
    assert data["synchronized_odds_verified"] is False
    assert "quote-capture timestamps" in data["data_note"]


def test_historical_import_skips_duplicate_rows(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    row = {
        "event_key": "repeat-game",
        "sport": "Hockey",
        "league": "Test League",
        "event_start_at": "2024-02-01T18:00:00Z",
        "selection": "Favorite",
        "odds_american": -180,
        "result": "win",
        "bookmaker": "Book A",
        "is_closing_line": True,
    }
    response = client.post(
        "/api/backtest/historical/import",
        json={"outcomes": [row, row]},
        headers={"X-Import-Key": "test-secret"},
    )
    assert response.status_code == 201
    assert response.json() == {"imported": 1, "skipped_duplicates": 1}


def test_backtest_does_not_mix_bookmakers(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = []
    for event, book in [("game-a", "Book A"), ("game-b", "Book B")]:
        rows.append({
            "event_key": event,
            "sport": "Hockey",
            "league": "Test League",
            "event_start_at": "2024-02-01T18:00:00Z",
            "selection": event + " favorite",
            "odds_american": -150,
            "result": "win",
            "bookmaker": book,
            "is_closing_line": True,
        })
    imported = client.post(
        "/api/backtest/historical/import",
        json={"outcomes": rows},
        headers={"X-Import-Key": "test-secret"},
    )
    assert imported.status_code == 201
    response = client.get(
        "/api/backtest/moneyline-parlays",
        params={
            "category": "favorites",
            "legs": 2,
            "start_date": "2024-02-01",
            "end_date": "2024-02-01",
        },
    )
    assert response.status_code == 200
    assert response.json()["combinations_tested"] == 0


def test_straight_backtest_includes_spread_and_total_sides(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = [
        {"event_key":"spread-1","sport":"Basketball","league":"Test League","event_start_at":"2024-03-01T18:00:00Z","market_type":"spread","market_name":"Point Spread","selection":"Home -3.5","line_value":-3.5,"odds_american":-110,"result":"win","bookmaker":"Book A","is_closing_line":True},
        {"event_key":"spread-1","sport":"Basketball","league":"Test League","event_start_at":"2024-03-01T18:00:00Z","market_type":"spread","market_name":"Point Spread","selection":"Away +3.5","line_value":3.5,"odds_american":-110,"result":"loss","bookmaker":"Book A","is_closing_line":True},
        {"event_key":"total-1","sport":"Basketball","league":"Test League","event_start_at":"2024-03-01T20:00:00Z","market_type":"total","market_name":"Game Total","selection":"Over 215.5","line_value":215.5,"odds_american":-110,"result":"loss","bookmaker":"Book A","is_closing_line":True},
        {"event_key":"total-1","sport":"Basketball","league":"Test League","event_start_at":"2024-03-01T20:00:00Z","market_type":"total","market_name":"Game Total","selection":"Under 215.5","line_value":215.5,"odds_american":-110,"result":"win","bookmaker":"Book A","is_closing_line":True},
    ]
    imported = client.post("/api/backtest/markets/import", json={"outcomes": rows}, headers={"X-Import-Key":"test-secret"})
    assert imported.status_code == 201
    assert imported.json()["imported"] == 4
    spreads = client.get("/api/backtest/straight-bets", params={"start_date":"2024-03-01","end_date":"2024-03-01","market_type":"spread"})
    assert spreads.status_code == 200
    assert spreads.json()["bets_tested"] == 2
    assert spreads.json()["wins"] == 1 and spreads.json()["losses"] == 1
    totals = client.get("/api/backtest/straight-bets", params={"start_date":"2024-03-01","end_date":"2024-03-01","market_type":"total"})
    assert totals.status_code == 200
    assert totals.json()["bets_tested"] == 2
    assert totals.json()["wins"] == 1 and totals.json()["losses"] == 1


def test_straight_backtest_supports_player_props_and_moneylines(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = []
    for kind, selection, result in [("moneyline","Home","win"),("player_prop","Over 24.5 points","win"),("player_prop","Under 24.5 points","loss")]:
        rows.append({"event_key":"event-"+kind,"sport":"Basketball","league":"Test League","event_start_at":"2024-03-02T18:00:00Z","market_type":kind,"market_name":"Player Points" if kind=="player_prop" else "Moneyline","selection":selection,"line_value":24.5 if kind=="player_prop" else None,"odds_american":-110,"result":result,"bookmaker":"Book A","is_closing_line":True})
    imported = client.post("/api/backtest/markets/import", json={"outcomes":rows}, headers={"X-Import-Key":"test-secret"})
    assert imported.status_code == 201
    props = client.get("/api/backtest/straight-bets", params={"start_date":"2024-03-02","end_date":"2024-03-02","market_type":"player_prop"})
    assert props.status_code == 200 and props.json()["bets_tested"] == 2
    moneyline = client.get("/api/backtest/straight-bets", params={"start_date":"2024-03-02","end_date":"2024-03-02","market_type":"moneyline"})
    assert moneyline.status_code == 200 and moneyline.json()["bets_tested"] == 1


def test_straight_backtest_can_filter_by_bookmaker_and_market_name(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = []
    for book, name, result in [("Book A", "Player Points", "win"), ("Book B", "Player Points", "loss"), ("Book A", "Player Rebounds", "loss")]:
        rows.append({"event_key":f"game-{book}-{name}","sport":"Basketball","league":"Test League","event_start_at":"2024-03-03T18:00:00Z","market_type":"player_prop","market_name":name,"selection":"Over 20.5","line_value":20.5,"odds_american":-110,"result":result,"bookmaker":book,"is_closing_line":True})
    imported = client.post("/api/backtest/markets/import", json={"outcomes":rows}, headers={"X-Import-Key":"test-secret"})
    assert imported.status_code == 201
    response = client.get("/api/backtest/straight-bets", params={"start_date":"2024-03-03","end_date":"2024-03-03","market_type":"player_prop","bookmaker":"Book A","market_name":"Player Points"})
    assert response.status_code == 200
    data = response.json()
    assert data["bets_tested"] == 1 and data["wins"] == 1
    assert data["bookmaker"] == "Book A" and data["market_name"] == "Player Points"


def test_straight_backtest_reports_odds_band_performance(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = [
        {"event_key":"band-a","sport":"Basketball","league":"Test","event_start_at":"2024-04-01T18:00:00Z","market_type":"moneyline","market_name":"Moneyline","selection":"Favorite","odds_american":-200,"result":"win","bookmaker":"Book A","is_closing_line":True},
        {"event_key":"band-b","sport":"Basketball","league":"Test","event_start_at":"2024-04-01T19:00:00Z","market_type":"moneyline","market_name":"Moneyline","selection":"Favorite","odds_american":-180,"result":"loss","bookmaker":"Book A","is_closing_line":True},
        {"event_key":"band-c","sport":"Basketball","league":"Test","event_start_at":"2024-04-01T20:00:00Z","market_type":"moneyline","market_name":"Moneyline","selection":"Underdog","odds_american":150,"result":"win","bookmaker":"Book A","is_closing_line":True},
    ]
    imported = client.post("/api/backtest/markets/import", json={"outcomes":rows}, headers={"X-Import-Key":"test-secret"})
    assert imported.status_code == 201
    response = client.get("/api/backtest/straight-bets", params={"start_date":"2024-04-01","end_date":"2024-04-01","stake":10})
    assert response.status_code == 200
    data = response.json()
    bands = {item["odds_band"]: item for item in data["odds_band_breakdown"]}
    assert bands["-200 to -151"]["bets_tested"] == 2
    assert bands["-200 to -151"]["wins"] == 1
    assert bands["+150 to +199"]["wins"] == 1
    assert data["bets_tested"] == 3

def test_straight_backtest_groups_both_even_money_price_formats(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = [
        {"event_key":"even-a","sport":"Hockey","league":"Test","event_start_at":"2024-04-02T18:00:00Z","market_type":"moneyline","market_name":"Moneyline","selection":"Side A","odds_american":-100,"result":"win","bookmaker":"Book A","is_closing_line":True},
        {"event_key":"even-b","sport":"Hockey","league":"Test","event_start_at":"2024-04-02T19:00:00Z","market_type":"moneyline","market_name":"Moneyline","selection":"Side B","odds_american":100,"result":"loss","bookmaker":"Book A","is_closing_line":True},
    ]
    imported = client.post("/api/backtest/markets/import", json={"outcomes":rows}, headers={"X-Import-Key":"test-secret"})
    assert imported.status_code == 201
    response = client.get("/api/backtest/straight-bets", params={"start_date":"2024-04-02","end_date":"2024-04-02","stake":10})
    assert response.status_code == 200
    bands = {item["odds_band"]: item for item in response.json()["odds_band_breakdown"]}
    assert bands["Even money (-100 / +100)"]["bets_tested"] == 2


def test_straight_backtest_returns_comparison_breakdowns(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = [
        {"event_key":"group-a","sport":"Basketball","league":"NBA","event_start_at":"2024-05-01T18:00:00Z","market_type":"spread","market_name":"Point Spread","selection":"Home -3.5","line_value":-3.5,"odds_american":-110,"result":"win","bookmaker":"Book A","is_closing_line":True},
        {"event_key":"group-b","sport":"Basketball","league":"NBA","event_start_at":"2024-05-01T19:00:00Z","market_type":"total","market_name":"Game Total","selection":"Over 210.5","line_value":210.5,"odds_american":100,"result":"loss","bookmaker":"Book B","is_closing_line":True},
        {"event_key":"group-c","sport":"Hockey","league":"NHL","event_start_at":"2024-05-01T20:00:00Z","market_type":"moneyline","market_name":"Moneyline","selection":"Home","odds_american":150,"result":"win","bookmaker":"Book A","is_closing_line":True},
    ]
    imported = client.post(
        "/api/backtest/markets/import",
        json={"outcomes": rows},
        headers={"X-Import-Key": "test-secret"},
    )
    assert imported.status_code == 201
    response = client.get(
        "/api/backtest/straight-bets",
        params={"start_date": "2024-05-01", "end_date": "2024-05-01", "stake": 10},
    )
    assert response.status_code == 200
    data = response.json()
    assert {item["name"]: item["bets_tested"] for item in data["sport_breakdown"]} == {
        "Basketball": 2, "Hockey": 1
    }
    assert {item["name"]: item["bets_tested"] for item in data["league_breakdown"]} == {
        "NBA": 2, "NHL": 1
    }
    assert {item["name"]: item["bets_tested"] for item in data["market_breakdown"]} == {
        "spread": 1, "total": 1, "moneyline": 1
    }
    assert {item["name"]: item["bets_tested"] for item in data["bookmaker_breakdown"]} == {
        "Book A": 2, "Book B": 1
    }





def test_historical_market_import_rejects_timezone_naive_event_time(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    row = {
        "event_key": "naive-time",
        "sport": "Basketball",
        "league": "NBA",
        "event_start_at": "2024-06-02T18:00:00",
        "market_type": "moneyline",
        "market_name": "Moneyline",
        "selection": "Home",
        "odds_american": -110,
        "result": "win",
        "bookmaker": "Book A",
        "is_closing_line": True,
    }
    response = client.post(
        "/api/backtest/markets/import",
        json={"outcomes": [row]},
        headers={"X-Import-Key": "test-secret"},
    )
    assert response.status_code == 422
    assert "timezone" in response.text.lower()


def test_straight_backtest_distinguishes_quote_count_from_unique_events(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = [
        {"event_key":"shared-game","sport":"Basketball","league":"NBA","event_start_at":"2024-06-02T18:00:00Z","market_type":"moneyline","market_name":"Moneyline","selection":"Home","odds_american":-110,"result":"win","bookmaker":"Book A","is_closing_line":True},
        {"event_key":"shared-game","sport":"Basketball","league":"NBA","event_start_at":"2024-06-02T18:00:00Z","market_type":"moneyline","market_name":"Moneyline","selection":"Home","odds_american":-105,"result":"win","bookmaker":"Book B","is_closing_line":True},
        {"event_key":"other-game","sport":"Basketball","league":"NBA","event_start_at":"2024-06-02T19:00:00Z","market_type":"moneyline","market_name":"Moneyline","selection":"Away","odds_american":-110,"result":"loss","bookmaker":"Book A","is_closing_line":True},
    ]
    imported = client.post(
        "/api/backtest/markets/import",
        json={"outcomes": rows},
        headers={"X-Import-Key": "test-secret"},
    )
    assert imported.status_code == 201
    response = client.get(
        "/api/backtest/straight-bets",
        params={"start_date": "2024-06-02", "end_date": "2024-06-02"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["bets_tested"] == 3
    assert data["unique_events_tested"] == 2
    assert "not independent observations" in data["data_note"]
    assert "quote-level" in data["data_note"]

def test_straight_backtest_reports_fixed_tier_stake_results(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = [
        {"event_key":"tier-a","sport":"Basketball","league":"NBA","event_start_at":"2024-06-01T18:00:00Z","market_type":"moneyline","market_name":"Moneyline","selection":"Home","odds_american":-110,"result":"win","bookmaker":"Book A","is_closing_line":True},
        {"event_key":"tier-b","sport":"Basketball","league":"NBA","event_start_at":"2024-06-01T19:00:00Z","market_type":"moneyline","market_name":"Moneyline","selection":"Away","odds_american":-110,"result":"loss","bookmaker":"Book A","is_closing_line":True},
    ]
    imported = client.post(
        "/api/backtest/markets/import",
        json={"outcomes": rows},
        headers={"X-Import-Key": "test-secret"},
    )
    assert imported.status_code == 201
    response = client.get(
        "/api/backtest/straight-bets",
        params={"start_date": "2024-06-01", "end_date": "2024-06-01"},
    )
    assert response.status_code == 200
    tiers = {item["tier"]: item for item in response.json()["tier_stake_breakdown"]}
    assert set(tiers) == {"Lean", "Strong", "Elite"}
    assert tiers["Lean"]["stake_per_bet"] == 10
    assert tiers["Lean"]["total_staked"] == 20
    assert tiers["Lean"]["net_profit"] == -0.91
    assert tiers["Strong"]["net_profit"] == -1.82
    assert tiers["Elite"]["net_profit"] == -2.73
    assert tiers["Lean"]["win_rate_percent"] == 50
    assert response.json()["win_rate_95_ci_low_percent"] == pytest.approx(9.45, abs=0.02)
    assert response.json()["win_rate_95_ci_high_percent"] == pytest.approx(90.55, abs=0.02)


def test_parlay_backtest_excludes_pushes_from_roi_stake_denominator(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = [
        {"event_key":"push-a","sport":"Basketball","league":"Test","event_start_at":"2024-07-01T18:00:00Z","selection":"Side A","odds_american":-110,"result":"push","bookmaker":"Book A","is_closing_line":True},
        {"event_key":"push-b","sport":"Basketball","league":"Test","event_start_at":"2024-07-01T19:00:00Z","selection":"Side B","odds_american":-110,"result":"push","bookmaker":"Book A","is_closing_line":True},
        {"event_key":"win-c","sport":"Basketball","league":"Test","event_start_at":"2024-07-01T20:00:00Z","selection":"Side C","odds_american":-110,"result":"win","bookmaker":"Book A","is_closing_line":True},
    ]
    imported = client.post(
        "/api/backtest/historical/import",
        json={"outcomes": rows},
        headers={"X-Import-Key": "test-secret"},
    )
    assert imported.status_code == 201
    response = client.get(
        "/api/backtest/moneyline-parlays",
        params={"category":"favorites","legs":2,"start_date":"2024-07-01","end_date":"2024-07-01","stake":10},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["combinations_tested"] == 3
    assert data["pushes"] == 1
    assert data["wins"] == 2
    assert data["total_staked"] == 20
    assert data["roi_percent"] == pytest.approx(90.91, abs=0.02)



def test_pick_odds_snapshots_calculate_price_clv_only_on_same_line():
    created = client.post("/api/picks", json=sample_pick(line_value=-3.5))
    assert created.status_code == 201
    pick_id = created.json()["id"]
    snapshot = client.post(f"/api/picks/{pick_id}/odds-snapshots", json={
        "bookmaker": "Book A", "source": "manual",
        "odds_american": -120, "line_value": -3.5,
        "snapshot_type": "closing", "observed_at": past_time(),
    })
    assert snapshot.status_code == 201
    clv = client.get(f"/api/picks/{pick_id}/clv")
    assert clv.status_code == 200
    item = clv.json()["closing_snapshots"][0]
    assert item["same_line_comparison"] is True
    assert item["closing_line_value_percentage_points"] == pytest.approx(2.17, abs=0.02)


def test_pick_clv_does_not_compare_different_spread_lines():
    created = client.post("/api/picks", json=sample_pick(line_value=-3.5))
    pick_id = created.json()["id"]
    snapshot = client.post(f"/api/picks/{pick_id}/odds-snapshots", json={
        "bookmaker": "Book A", "odds_american": -110, "line_value": -4.5,
        "snapshot_type": "closing", "observed_at": past_time(),
    })
    assert snapshot.status_code == 201
    item = client.get(f"/api/picks/{pick_id}/clv").json()["closing_snapshots"][0]
    assert item["same_line_comparison"] is False
    assert item["closing_line_value_percentage_points"] is None


def test_pick_odds_snapshot_cannot_be_recorded_after_event_start():
    created = client.post("/api/picks", json=sample_pick())
    pick_id = created.json()["id"]
    response = client.post(f"/api/picks/{pick_id}/odds-snapshots", json={
        "bookmaker": "Book A", "odds_american": -115,
        "snapshot_type": "closing", "observed_at": future_time(hours=3),
    })
    assert response.status_code == 400



def test_pick_odds_snapshot_history_is_returned_in_time_order():
    created = client.post("/api/picks", json=sample_pick(event_start_at=future_time(hours=4)))
    pick_id = created.json()["id"]
    now = datetime.now(timezone.utc)
    for hours, odds, kind in [(3, -105, "opening"), (2, -115, "update"), (1, -120, "closing")]:
        response = client.post(f"/api/picks/{pick_id}/odds-snapshots", json={
            "bookmaker": "Book A", "source": "manual", "odds_american": odds,
            "snapshot_type": kind, "observed_at": (now - timedelta(hours=hours)).isoformat(),
        })
        assert response.status_code == 201
    history = client.get(f"/api/picks/{pick_id}/odds-snapshots")
    assert history.status_code == 200
    assert [item["snapshot_type"] for item in history.json()] == ["opening", "update", "closing"]
    assert [item["odds_american"] for item in history.json()] == [-105, -115, -120]



def test_free_data_provider_registry_lists_sources_and_limits():
    response = client.get("/api/data/providers")
    assert response.status_code == 200
    providers = {item["id"]: item for item in response.json()["providers"]}
    assert "mlb_stats_api" in providers
    assert "sportscore" in providers
    assert "sportsdataverse" in providers
    assert "limitations" in providers["sportscore"]


def test_free_scoreboard_uses_provider_adapter(monkeypatch):
    expected = {
        "sport": "baseball",
        "provider": "mlb_stats_api",
        "checked_at": "2026-12-19T12:00:00+00:00",
        "source_url": "https://statsapi.mlb.com/example",
        "attribution_required": False,
        "data": {"dates": []},
        "note": "test",
    }
    monkeypatch.setattr(main_module, "scoreboard", lambda sport, date_value=None: expected)
    response = client.get("/api/data/scoreboard", params={"sport": "baseball", "date": "2026-12-19"})
    assert response.status_code == 200
    assert response.json()["provider"] == "mlb_stats_api"
    assert response.json()["data"] == {"dates": []}


def test_free_scoreboard_rejects_unsupported_sport():
    response = client.get("/api/data/scoreboard", params={"sport": "hockey"})
    assert response.status_code == 422



def test_sportscore_endpoint_returns_attributed_player_leader_data(monkeypatch):
    captured = {}
    def fake_get_json(url):
        captured["url"] = url
        return {"leaders": [{"name": "Example Player", "points": 30.1}]}
    monkeypatch.setattr(data_sources, "_get_json", fake_get_json)
    response = client.get(
        "/api/data/sportscore/leaders",
        params={"sport": "basketball", "slug": "nba", "limit": 10},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["provider"] == "sportscore"
    assert body["attribution_required"] is True
    assert body["data"]["leaders"][0]["points"] == 30.1
    assert "slug=nba" in captured["url"]
    assert "limit=10" in captured["url"]


def test_sportscore_endpoint_requires_competition_slug_for_standings():
    response = client.get(
        "/api/data/sportscore/standings",
        params={"sport": "basketball"},
    )
    assert response.status_code == 400


def test_free_scoreboard_accepts_cricket_and_tennis(monkeypatch):
    expected = {
        "sport": "tennis",
        "provider": "sportscore",
        "checked_at": "2026-12-19T12:00:00+00:00",
        "source_url": "https://sportscore.com/example",
        "attribution_required": True,
        "data": {"matches": []},
        "note": "test",
    }
    monkeypatch.setattr(main_module, "scoreboard", lambda sport, date_value=None: expected)
    response = client.get("/api/data/scoreboard", params={"sport": "tennis"})
    assert response.status_code == 200
    assert response.json()["provider"] == "sportscore"



def test_event_weather_route_returns_hourly_venue_conditions(monkeypatch):
    expected = {
        "provider": "open_meteo",
        "event_date": "2026-12-21",
        "event_hour_local": 19,
        "data_type": "forecast",
        "event_conditions": {"temperature_2m": 42, "wind_speed_10m": 14},
        "attribution_required": True,
    }
    captured = {}
    def fake_weather(latitude, longitude, event_date, event_hour=None):
        captured.update({
            "latitude": latitude,
            "longitude": longitude,
            "event_date": event_date,
            "event_hour": event_hour,
        })
        return expected
    monkeypatch.setattr(main_module, "event_weather", fake_weather)
    response = client.get(
        "/api/data/weather",
        params={"latitude": 42.27, "longitude": -89.09, "date": "2026-12-21", "event_hour": 19},
    )
    assert response.status_code == 200
    assert response.json()["provider"] == "open_meteo"
    assert response.json()["event_conditions"]["wind_speed_10m"] == 14
    assert captured == {
        "latitude": 42.27,
        "longitude": -89.09,
        "event_date": "2026-12-21",
        "event_hour": 19,
    }


def test_event_weather_rejects_invalid_coordinates_and_dates():
    bad_coordinates = client.get(
        "/api/data/weather",
        params={"latitude": 100, "longitude": -89, "date": "2026-12-21"},
    )
    bad_date = client.get(
        "/api/data/weather",
        params={"latitude": 42, "longitude": -89, "date": "not-a-date"},
    )
    assert bad_coordinates.status_code == 422
    assert bad_date.status_code == 422


def test_event_weather_adapter_selects_hourly_local_conditions(monkeypatch):
    target_date = (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()
    monkeypatch.setattr(
        data_sources,
        "_get_json",
        lambda url: {
            "timezone": "America/Chicago",
            "hourly": {
                "time": [f"{target_date}T18:00", f"{target_date}T19:00"],
                "temperature_2m": [40, 39],
                "wind_speed_10m": [12, 15],
            },
        },
    )
    result = data_sources.event_weather(42.27, -89.09, target_date, 19)
    assert result["data_type"] == "forecast"
    assert result["event_conditions"]["temperature_2m"] == 39
    assert result["event_conditions"]["wind_speed_10m"] == 15
    assert result["timezone"] == "America/Chicago"
    assert result["attribution_required"] is True


def test_event_weather_rejects_forecast_beyond_sixteen_days(monkeypatch):
    target_date = (datetime.now(timezone.utc).date() + timedelta(days=17)).isoformat()
    with pytest.raises(ValueError, match="up to 16 days"):
        data_sources.event_weather(42.27, -89.09, target_date)



def test_event_weather_uses_archive_supported_variables_for_past_games(monkeypatch):
    target_date = (datetime.now(timezone.utc).date() - timedelta(days=7)).isoformat()
    captured = {}
    def fake_get_json(url):
        captured["url"] = url
        return {
            "timezone": "America/Chicago",
            "hourly": {
                "time": [f"{target_date}T19:00"],
                "temperature_2m": [35],
                "precipitation": [0.02],
            },
        }
    monkeypatch.setattr(data_sources, "_get_json", fake_get_json)
    result = data_sources.event_weather(42.27, -89.09, target_date, 19)
    assert result["data_type"] == "historical_observation"
    assert "archive-api.open-meteo.com" in captured["url"]
    assert "precipitation_probability" not in captured["url"]
    assert result["event_conditions"]["temperature_2m"] == 35



def test_venue_lookup_distinguishes_fixed_dome_open_air_and_retractable():
    lambeau = client.get("/api/data/venues/Lambeau%20Field").json()
    allegiant = client.get("/api/data/venues/Allegiant%20Stadium").json()
    att_unknown = client.get("/api/data/venues/AT%26T%20Stadium").json()
    att_open = client.get("/api/data/venues/AT%26T%20Stadium", params={"roof_status": "open"}).json()
    assert lambeau["roof_type"] == "open_air"
    assert lambeau["weather_impact"] == "outdoor_conditions_apply"
    assert allegiant["roof_type"] == "fixed_dome"
    assert allegiant["roof_status"] == "closed"
    assert allegiant["weather_impact"] == "not_applicable_to_play"
    assert att_unknown["roof_type"] == "retractable"
    assert att_unknown["roof_status"] == "unknown"
    assert att_unknown["weather_impact"] == "unknown_until_roof_status_confirmed"
    assert att_open["roof_status"] == "open"
    assert att_open["weather_impact"] == "outdoor_conditions_apply"


def test_unknown_venue_is_not_assumed_outdoors():
    result = client.get("/api/data/venues/Unlisted%20Stadium").json()
    assert result["roof_type"] == "unknown"
    assert result["weather_impact"] == "unknown"
    assert result["coordinates"] is None


def test_loan_depot_park_is_retractable_not_fixed_dome():
    result = client.get("/api/data/venues/loanDepot%20park").json()
    assert result["roof_type"] == "retractable"
    assert result["roof_status"] == "unknown"
    assert result["weather_impact"] == "unknown_until_roof_status_confirmed"



def test_event_context_skips_weather_for_fixed_dome(monkeypatch):
    def should_not_fetch(*args, **kwargs):
        raise AssertionError("Outdoor weather must not be fetched for a fixed dome")
    monkeypatch.setattr(main_module, "event_weather", should_not_fetch)
    response = client.get(
        "/api/data/event-context",
        params={"venue_name": "Allegiant Stadium", "date": "2026-12-21"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["venue"]["roof_type"] == "fixed_dome"
    assert data["weather"] is None
    assert data["weather_decision"] == "ignored_indoor_game"


def test_event_context_blocks_retractable_roof_weather_until_confirmed(monkeypatch):
    def should_not_fetch(*args, **kwargs):
        raise AssertionError("Weather must be blocked while roof status is unknown")
    monkeypatch.setattr(main_module, "event_weather", should_not_fetch)
    response = client.get(
        "/api/data/event-context",
        params={"venue_name": "AT&T Stadium", "date": "2026-12-21"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["venue"]["roof_type"] == "retractable"
    assert data["venue"]["roof_status"] == "unknown"
    assert data["weather"] is None
    assert data["weather_decision"] == "blocked_until_retractable_roof_status_confirmed"


def test_event_context_uses_weather_for_verified_open_air_venue(monkeypatch):
    monkeypatch.setattr(
        main_module,
        "event_weather",
        lambda latitude, longitude, event_date, event_hour=None: {
            "provider": "test_weather",
            "latitude": latitude,
            "longitude": longitude,
            "event_date": event_date,
        },
    )
    response = client.get(
        "/api/data/event-context",
        params={"venue_name": "Lambeau Field", "date": "2026-12-21", "event_hour": 19},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["weather_decision"] == "usable_as_outdoor_game_conditions"
    assert data["weather"]["provider"] == "test_weather"
    assert data["venue"]["roof_type"] == "open_air"



def sample_observation(**overrides):
    data = {
        "sport": "Basketball",
        "league": "NBA",
        "event_key": "nba-2026-12-20-lal-bos",
        "event_start_at": future_time(hours=8),
        "entity_type": "player",
        "entity_id": "player-23",
        "entity_name": "Example Player",
        "metric": "points_per_game",
        "value_number": 27.4,
        "value_text": None,
        "unit": "points",
        "source": "test_provider",
        "source_record_id": "record-001",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "context": {"season": "2026", "sample_size": 20},
    }
    data.update(overrides)
    return data


def test_data_observation_import_requires_configured_secret(monkeypatch):
    monkeypatch.delenv("HISTORICAL_IMPORT_KEY", raising=False)
    response = client.post(
        "/api/data/observations/import",
        json={"observations": [sample_observation()]},
    )
    assert response.status_code == 503


def test_data_observation_import_deduplicates_and_preserves_provenance(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    row = sample_observation()
    response = client.post(
        "/api/data/observations/import",
        headers={"X-Import-Key": "test-secret"},
        json={"observations": [row, row]},
    )
    assert response.status_code == 201
    assert response.json() == {"imported": 1, "skipped_duplicates": 1, "existing_records_refreshed_or_updated": 1}

    listed = client.get(
        "/api/data/observations",
        params={"sport": "basketball", "entity_type": "player", "entity_id": "player-23"},
    )
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    saved = listed.json()[0]
    assert saved["metric"] == "points_per_game"
    assert saved["value_number"] == 27.4
    assert saved["source"] == "test_provider"
    assert saved["context"]["sample_size"] == 20


def test_data_observation_import_rejects_timezone_naive_timestamps(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    row = sample_observation(observed_at="2026-12-19T12:00:00")
    response = client.post(
        "/api/data/observations/import",
        headers={"X-Import-Key": "test-secret"},
        json={"observations": [row]},
    )
    assert response.status_code == 422
    assert "timezone" in response.text.lower()


def test_data_observation_import_rejects_missing_metric_value(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    row = sample_observation(value_number=None, value_text=None)
    response = client.post(
        "/api/data/observations/import",
        headers={"X-Import-Key": "test-secret"},
        json={"observations": [row]},
    )
    assert response.status_code == 422


def test_data_observation_import_rejects_invalid_secret(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    response = client.post(
        "/api/data/observations/import",
        headers={"X-Import-Key": "wrong-secret"},
        json={"observations": [sample_observation()]},
    )
    assert response.status_code == 401



def test_data_quality_reports_fresh_and_stale_observations(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    fresh = sample_observation(
        metric="injury_status",
        source_record_id="injury-fresh",
        observed_at=datetime.now(timezone.utc).isoformat(),
        value_text="questionable",
        value_number=None,
    )
    stale = sample_observation(
        metric="lineup",
        source_record_id="lineup-old",
        observed_at=(datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(),
        value_text="projected",
        value_number=None,
    )
    unknown = sample_observation(
        metric="custom_metric",
        source_record_id="custom-1",
        observed_at=datetime.now(timezone.utc).isoformat(),
    )
    response = client.post(
        "/api/data/observations/import",
        headers={"X-Import-Key": "test-secret"},
        json={"observations": [fresh, stale, unknown]},
    )
    assert response.status_code == 201

    quality = client.get("/api/data/quality")
    assert quality.status_code == 200
    data = quality.json()
    injury = next(row for row in data["groups"] if row["metric"] == "injury_status")
    lineup = next(row for row in data["groups"] if row["metric"] == "lineup")
    custom = next(row for row in data["groups"] if row["metric"] == "custom_metric")
    assert injury["observations"] == 1
    assert injury["freshness"] == "fresh"
    assert injury["freshness_limit_seconds"] == 1800
    assert lineup["freshness"] == "stale"
    assert custom["used_default_freshness_policy"] is True
    assert data["total_observations"] == 3
    assert data["fresh_groups"] == 2
    assert data["stale_groups"] == 1
    # The frontend's public contract is summary; groups remains backward compatible.
    assert data["summary"] == data["groups"]



def test_mlb_player_stats_adapter_builds_official_stats_request(monkeypatch):
    captured = {}
    def fake_get_json(url):
        captured["url"] = url
        return {"stats": [{"group": {"displayName": "hitting"}, "splits": []}]}
    monkeypatch.setattr(data_sources, "_get_json", fake_get_json)
    result = data_sources.mlb_player_stats(660271, 2026, "hitting", "season")
    assert result["provider"] == "mlb_stats_api"
    assert result["person_id"] == 660271
    assert result["season"] == 2026
    assert "stats=season" in captured["url"]
    assert "group=hitting" in captured["url"]


def test_mlb_player_stats_endpoint_returns_source_metadata(monkeypatch):
    monkeypatch.setattr(
        main_module,
        "mlb_player_stats",
        lambda person_id, season, group, stats: {
            "provider": "mlb_stats_api",
            "person_id": person_id,
            "season": season,
            "group": group,
            "data": {"stats": []},
        },
    )
    response = client.get(
        "/api/data/mlb/player/660271/stats",
        params={"season": 2026, "group": "pitching"},
    )
    assert response.status_code == 200
    assert response.json()["provider"] == "mlb_stats_api"
    assert response.json()["group"] == "pitching"


def test_mlb_roster_adapter_and_validation(monkeypatch):
    captured = {}
    def fake_get_json(url):
        captured["url"] = url
        return {"roster": [{"person": {"id": 1}}]}
    monkeypatch.setattr(data_sources, "_get_json", fake_get_json)
    result = data_sources.mlb_team_roster(147, 2026, "active")
    assert result["team_id"] == 147
    assert "rosterType=active" in captured["url"]
    with pytest.raises(ValueError, match="Roster type"):
        data_sources.mlb_team_roster(147, 2026, "injuredList")



def test_mlb_stats_normalizer_outputs_import_ready_player_observations():
    payload = {
        "stats": [{
            "group": {"displayName": "hitting"},
            "splits": [{
                "season": "2026",
                "stat": {
                    "gamesPlayed": 120,
                    "homeRuns": 31,
                    "strikeOuts": 88,
                    "avg": ".287",
                    "ops": ".901",
                    "playerName": "Example Player",
                },
            }],
        }],
    }
    rows = data_sources.normalize_mlb_player_stats(
        payload, 660271, 2026, "hitting", "season",
        observed_at="2026-12-19T12:00:00+00:00",
    )
    by_metric = {row["metric"]: row for row in rows}
    assert by_metric["home_runs"]["value_number"] == 31
    assert by_metric["avg"]["value_number"] == 0.287
    assert by_metric["ops"]["value_number"] == 0.901
    assert "playerName" not in by_metric
    assert by_metric["home_runs"]["entity_type"] == "player"
    assert by_metric["home_runs"]["entity_name"] == "Example Player"
    assert by_metric["home_runs"]["source"] == "mlb_stats_api"
    assert by_metric["home_runs"]["context"]["games_played"] == 120



def test_mlb_stats_normalized_rows_can_be_imported_into_observation_store(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    observation = {
        "sport": "baseball",
        "league": "MLB",
        "event_key": "",
        "event_start_at": None,
        "entity_type": "player",
        "entity_id": "660271",
        "entity_name": "Example Player",
        "metric": "home_runs",
        "value_number": 31,
        "value_text": None,
        "unit": "",
        "source": "mlb_stats_api",
        "source_record_id": "660271:2026:hitting:season:home_runs",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "context": {"season": "2026", "group": "hitting", "split": "season", "games_played": 120},
    }
    monkeypatch.setattr(
        main_module,
        "mlb_player_stats",
        lambda person_id, season, group, stats: {
            "provider": "mlb_stats_api",
            "normalized_observations": [observation],
        },
    )
    fetched = client.get(
        "/api/data/mlb/player/660271/stats",
        params={"season": 2026, "group": "hitting"},
    )
    assert fetched.status_code == 200
    imported = client.post(
        "/api/data/observations/import",
        headers={"X-Import-Key": "test-secret"},
        json={"observations": fetched.json()["normalized_observations"]},
    )
    assert imported.status_code == 201
    assert imported.json()["imported"] == 1
    saved = client.get(
        "/api/data/observations",
        params={"sport": "baseball", "entity_id": "660271", "metric": "home_runs"},
    )
    assert saved.status_code == 200
    assert saved.json()[0]["value_number"] == 31



def test_mlb_player_stats_refresh_stores_and_deduplicates_observations(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    row = sample_observation(
        sport="baseball",
        league="MLB",
        entity_type="player",
        entity_id="660271",
        metric="home_runs",
        value_number=31,
        value_text=None,
        source="mlb_stats_api",
        source_record_id="660271:2026:hitting:season:home_runs",
        observed_at="2026-12-19T12:00:00+00:00",
        context={"season": "2026", "games_played": 120},
    )
    monkeypatch.setattr(
        main_module,
        "mlb_player_stats",
        lambda person_id, season, group, stats: {
            "checked_at": "2026-12-19T12:00:00+00:00",
            "normalized_observations": [row],
        },
    )
    headers = {"X-Import-Key": "test-secret"}
    params = {"season": 2026, "group": "hitting"}
    first = client.post("/api/data/mlb/player/660271/stats/refresh", params=params, headers=headers)
    second = client.post("/api/data/mlb/player/660271/stats/refresh", params=params, headers=headers)
    assert first.status_code == 200
    assert first.json()["observations_inserted"] == 1
    assert second.status_code == 200
    assert second.json()["observations_inserted"] == 0
    assert second.json()["observations_already_present"] == 1


def test_mlb_player_stats_refresh_requires_import_secret(monkeypatch):
    monkeypatch.delenv("HISTORICAL_IMPORT_KEY", raising=False)
    response = client.post(
        "/api/data/mlb/player/660271/stats/refresh",
        params={"season": 2026},
    )
    assert response.status_code == 503



def test_mlb_roster_normalizer_outputs_player_status_and_position():
    payload = {
        "roster": [{
            "person": {"id": 660271, "fullName": "Example Player"},
            "position": {"abbreviation": "OF", "name": "Outfielder"},
            "status": {"code": "A", "description": "Active"},
        }],
    }
    rows = data_sources.normalize_mlb_roster(
        payload, 147, 2026, "active",
        observed_at="2026-12-19T12:00:00+00:00",
    )
    by_metric = {row["metric"]: row for row in rows}
    assert by_metric["roster_status"]["value_text"] == "Active"
    assert by_metric["roster_position"]["value_text"] == "OF"
    assert by_metric["roster_status"]["entity_id"] == "660271"
    assert by_metric["roster_status"]["context"]["team_id"] == 147


def test_mlb_roster_refresh_persists_normalized_player_data(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = [
        sample_observation(
            sport="baseball", league="MLB", entity_type="player",
            entity_id="660271", metric="roster_status", value_number=None,
            value_text="Active", source="mlb_stats_api",
            source_record_id="team:147:season:2026:active:player:660271:roster_status",
            observed_at="2026-12-19T12:00:00+00:00",
        ),
    ]
    monkeypatch.setattr(
        main_module,
        "mlb_team_roster",
        lambda team_id, season, roster_type: {
            "checked_at": "2026-12-19T12:00:00+00:00",
            "data": {"roster": [{"person": {"id": 660271}}]},
            "normalized_observations": rows,
        },
    )
    response = client.post(
        "/api/data/mlb/team/147/roster/refresh",
        params={"season": 2026, "roster_type": "active"},
        headers={"X-Import-Key": "test-secret"},
    )
    assert response.status_code == 200
    assert response.json()["players_returned"] == 1
    assert response.json()["observations_inserted"] == 1
    saved = client.get(
        "/api/data/observations",
        params={"sport": "baseball", "entity_id": "660271", "metric": "roster_status"},
    )
    assert saved.status_code == 200
    assert saved.json()[0]["value_text"] == "Active"



def test_mlb_scoreboard_normalizer_maps_event_status_and_team_scores():
    payload = {
        "dates": [{
            "games": [{
                "gamePk": 777001,
                "gameDate": "2026-07-04T18:10:00Z",
                "gameType": "R",
                "status": {"abstractGameState": "Live", "detailedState": "In Progress"},
                "teams": {
                    "away": {"team": {"id": 111, "name": "Away Club"}, "score": 4},
                    "home": {"team": {"id": 222, "name": "Home Club"}, "score": 3},
                },
            }],
        }],
    }
    rows = data_sources.normalize_mlb_scoreboard(
        payload, "2026-07-04", observed_at="2026-07-04T19:00:00+00:00"
    )
    values = {(r["entity_type"], r["entity_id"], r["metric"]): r for r in rows}
    assert values[("event", "777001", "game_status")]["value_text"] == "In Progress"
    assert values[("team", "111", "away_score")]["value_number"] == 4
    assert values[("team", "222", "home_score")]["value_number"] == 3
    assert values[("event", "777001", "game_status")]["event_key"] == "mlb:777001"


def test_mlb_scoreboard_refresh_ingests_normalized_game_data(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = [{
        "sport": "baseball", "league": "MLB", "event_key": "mlb:777001",
        "event_start_at": "2026-07-04T18:10:00Z", "entity_type": "event",
        "entity_id": "777001", "entity_name": "", "metric": "game_status",
        "value_number": None, "value_text": "Final", "unit": "",
        "source": "mlb_stats_api", "source_record_id": "mlb:777001:2026-07-04:game_status",
        "observed_at": "2026-07-04T21:00:00Z", "context": {"game_date": "2026-07-04"},
    }]
    monkeypatch.setattr(
        main_module, "mlb_scoreboard",
        lambda game_date: {
            "checked_at": "2026-07-04T21:00:00Z",
            "games_returned": 1, "normalized_observations": rows,
        },
    )
    response = client.post(
        "/api/data/mlb/scoreboard/refresh",
        params={"date": "2026-07-04"},
        headers={"X-Import-Key": "test-secret"},
    )
    assert response.status_code == 200
    assert response.json()["games_returned"] == 1
    assert response.json()["observations_inserted"] == 1
    again = client.post(
        "/api/data/mlb/scoreboard/refresh",
        params={"date": "2026-07-04"},
        headers={"X-Import-Key": "test-secret"},
    )
    assert again.status_code == 200
    assert again.json()["observations_inserted"] == 0
    assert again.json()["observations_already_present"] == 1


def test_mlb_scoreboard_refresh_rejects_missing_secret(monkeypatch):
    monkeypatch.delenv("HISTORICAL_IMPORT_KEY", raising=False)
    response = client.post("/api/data/mlb/scoreboard/refresh", params={"date": "2026-07-04"})
    assert response.status_code == 503


def test_nflverse_registry_covers_in_season_data():
    providers = {item["id"]: item for item in data_sources.PROVIDERS}
    assert {"nfl"} <= set(providers["nflverse"]["sports"])
    assert {"injury_reports", "depth_charts", "weekly_player_stats"} <= set(providers["nflverse"]["data"])


def test_nflverse_data_uses_free_release_csv(monkeypatch):
    captured = {}
    def fake_rows(url):
        captured["url"] = url
        return [{"season": "2026", "week": "16", "home_team": "GB"}]
    monkeypatch.setattr(data_sources, "_get_csv_rows", fake_rows)
    result = data_sources.nflverse_data("injuries", 2026)
    assert result["row_count"] == 1
    assert "injuries_2026.csv" in captured["url"]
    assert result["provider"] == "nflverse"
    pbp = data_sources.nflverse_data("play_by_play", 2026)
    assert pbp["resource"] == "play_by_play"
    assert "play_by_play_2026.csv" in captured["url"]


def test_nflverse_rejects_seasonless_player_stats():
    with pytest.raises(ValueError):
        data_sources.nflverse_data("player_stats")


def test_ncaab_scoreboard_builds_correct_daily_route(monkeypatch):
    captured = {}
    def fake_json(url):
        captured["url"] = url
        return {}
    monkeypatch.setattr(data_sources, "_get_json", fake_json)
    result = data_sources.ncaa_basketball_data("scoreboard", "2026-12-19")
    assert captured["url"].endswith("/scoreboard/basketball-men/d1/2026/12/19/all-conf")
    assert result["sport"] == "ncaab"


def test_ncaab_current_schedule_uses_supported_schedule_alt_route(monkeypatch):
    captured = {}
    def fake_json(url):
        captured["url"] = url
        return {}
    monkeypatch.setattr(data_sources, "_get_json", fake_json)
    data_sources.ncaa_basketball_data("schedule", season=2026)
    assert captured["url"].endswith("/schedule-alt/basketball-men/d1/2026")


def test_ncaab_rankings_uses_ap_route(monkeypatch):
    captured = {}
    def fake_json(url):
        captured["url"] = url
        return {}
    monkeypatch.setattr(data_sources, "_get_json", fake_json)
    data_sources.ncaa_basketball_data("rankings")
    assert captured["url"].endswith("/rankings/basketball-men/d1/associated-press")


def test_nhl_score_route_uses_official_web_host(monkeypatch):
    captured = {}
    def fake_json(url):
        captured["url"] = url
        return {"games": []}
    monkeypatch.setattr(data_sources, "_get_json", fake_json)
    result = data_sources.nhl_data("score", "2026-12-19")
    assert captured["url"] == "https://api-web.nhle.com/v1/score/2026-12-19"
    assert result["sport"] == "nhl"


def test_priority_sports_routes_validate_resource_and_return_provider(monkeypatch):
    monkeypatch.setattr(main_module, "nflverse_data", lambda resource, season: {
        "provider": "nflverse", "sport": "nfl", "resource": resource, "data": []
    })
    nfl = client.get("/api/data/pro/nfl/injuries", params={"season": 2026})
    assert nfl.status_code == 200
    assert nfl.json()["sport"] == "nfl"

    monkeypatch.setattr(main_module, "ncaa_basketball_data", lambda resource, date_value, season, game_id, stat_path: {
        "provider": "ncaa_api", "sport": "ncaab", "resource": resource, "data": {}
    })
    ncaab = client.get("/api/data/pro/ncaab/scoreboard", params={"date": "2026-12-19"})
    assert ncaab.status_code == 200
    assert ncaab.json()["sport"] == "ncaab"

    monkeypatch.setattr(main_module, "nhl_data", lambda resource, date_value, game_id, team, player_id: {
        "provider": "nhl_web_api", "sport": "nhl", "resource": resource, "data": {}
    })
    nhl = client.get("/api/data/pro/nhl/score", params={"date": "2026-12-19"})
    assert nhl.status_code == 200
    assert nhl.json()["sport"] == "nhl"


def test_priority_sports_route_rejects_unknown_sport():
    response = client.get("/api/data/pro/mlb/score")
    assert response.status_code == 422


def test_nfl_snap_count_refresh_maps_pfr_ids_to_gsis_and_attaches_game_context(monkeypatch):
    from app.models import DataObservation
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    def fake_nflverse(resource, season):
        rows = {
            "snap_counts": [{
                "pfr_player_id": "pfr-123", "player": "Example Receiver", "position": "WR",
                "team": "GB", "opponent": "CHI", "season": "2026", "week": "16",
                "game_id": "2026_16_GB_CHI", "offense_snaps": "58", "offense_pct": "0.91",
            }],
            "rosters": [{"pfr_id": "pfr-123", "gsis_id": "gsis-123"}],
            "schedules": [{
                "game_id": "2026_16_GB_CHI", "gameday": "2026-12-19",
                "away_team": "GB", "home_team": "CHI",
            }],
        }
        return {
            "provider": "nflverse", "source_url": f"https://example.test/{resource}.csv",
            "checked_at": "2026-12-20T04:00:00+00:00", "data": rows.get(resource, []),
        }
    monkeypatch.setattr(main_module, "nflverse_data", fake_nflverse)
    monkeypatch.setattr(main_module, "espn_league_scoreboard", lambda sport, league, date_value: {
        "data": {"events": [{
            "id": "401777778", "date": "2026-12-19T18:00:00Z",
            "competitions": [{"competitors": [
                {"homeAway": "away", "team": {"abbreviation": "GB"}},
                {"homeAway": "home", "team": {"abbreviation": "CHI"}},
            ]}],
        }]},
    })
    response = client.post(
        "/api/data/pro/nfl/snap_counts/refresh?season=2026",
        headers={"X-Import-Key": "test-secret"},
    )
    assert response.status_code == 200
    db = TestingSessionLocal()
    snap = db.query(DataObservation).filter(
        DataObservation.event_key == "espn:football:NFL:401777778",
        DataObservation.entity_id == "gsis-123",
        DataObservation.metric == "snap_pct",
    ).first()
    assert snap is not None
    assert snap.value_number == pytest.approx(91.0)
    assert snap.context["pfr_player_id"] == "pfr-123"
    assert snap.context["opponent_team"] == "CHI"
    assert snap.context["home_away"] == "away"
    assert snap.context["game_date"] == "2026-12-19"
    assert snap.event_start_at is not None
    assert snap.event_start_at.isoformat().startswith("2026-12-19T18:00:00")
    # Snap participation alone must not be converted into zero red-zone usage:
    # PBP coverage and player-level opportunities are separate evidence.
    fabricated_zero = db.query(DataObservation).filter(
        DataObservation.event_key == "espn:football:NFL:401777778",
        DataObservation.entity_id == "gsis-123",
        DataObservation.metric == "red_zone_targets",
    ).first()
    assert fabricated_zero is None
    db.close()


def test_nfl_prop_baseline_includes_latest_injury_and_depth_chart_context():
    from app.models import DataObservation
    with TestingSessionLocal() as db:
        db.add_all([
            DataObservation(
                sport="nfl", league="NFL", entity_type="player", entity_id="nfl-prop-1",
                entity_name="Example Receiver", metric="injury_status", value_text="Questionable",
                source="nflverse", source_record_id="nfl-injury-1", event_key="",
                observed_at=datetime(2026, 12, 18, tzinfo=timezone.utc), context={"week": "16"},
            ),
            DataObservation(
                sport="nfl", league="NFL", entity_type="player", entity_id="nfl-prop-1",
                entity_name="Example Receiver", metric="practice_status", value_text="Limited",
                source="nflverse", source_record_id="nfl-practice-1", event_key="",
                observed_at=datetime(2026, 12, 19, tzinfo=timezone.utc), context={"week": "16"},
            ),
            DataObservation(
                sport="nfl", league="NFL", entity_type="player", entity_id="nfl-prop-1",
                entity_name="Example Receiver", metric="depth_chart_position", value_text="WR1",
                source="nflverse", source_record_id="nfl-depth-1", event_key="",
                observed_at=datetime(2026, 12, 19, 1, tzinfo=timezone.utc), context={"week": "16"},
            ),
        ])
        db.commit()
    response = client.get(
        "/api/data/players/nfl-prop-1/prop-baseline",
        params={"sport": "nfl", "metric": "receiving_yards"},
    )
    assert response.status_code == 200
    availability = response.json()["player_availability"]
    assert availability["injury_status"]["value"] == "Questionable"
    assert availability["practice_status"]["value"] == "Limited"
    assert availability["depth_chart_position"]["value"] == "WR1"


def test_nfl_depth_chart_rows_normalize_without_unbound_event_key():
    rows = data_sources.normalize_nfl_rows("depth_charts", [{
        "gsis_id": "player-depth-1", "full_name": "Example Receiver",
        "team": "GB", "position": "WR", "season": "2026", "week": "16",
        "game_id": "2026_16_GB_CHI", "depth_position": "WR1",
    }], observed_at="2026-12-20T04:00:00+00:00")
    assert len(rows) == 1
    assert rows[0]["event_key"] == "nfl:2026_16_GB_CHI"
    assert rows[0]["metric"] == "depth_chart_position"
    assert rows[0]["value_text"] == "WR1"


def test_nfl_snap_counts_normalize_player_workload_metrics():
    rows = data_sources.normalize_nfl_rows("snap_counts", [{
        "pfr_player_id": "pfr-123", "player": "Example Receiver", "position": "WR",
        "team": "GB", "opponent": "CHI", "season": "2026", "week": "16",
        "game_id": "2026_16_GB_CHI", "offense_snaps": "58", "offense_pct": "0.91",
        "defense_snaps": "0", "defense_pct": "0.00", "st_snaps": "4", "st_pct": "0.08",
    }], observed_at="2026-12-20T04:00:00+00:00")
    metrics = {row["metric"]: row for row in rows}
    assert metrics["snap_pct"]["value_number"] == pytest.approx(91.0)
    assert metrics["snap_pct"]["unit"] == "percent"
    assert metrics["offense_snaps"]["value_number"] == 58
    assert metrics["special_teams_snaps"]["value_number"] == 4
    assert metrics["snap_pct"]["entity_id"] == "pfr-123"
    assert metrics["snap_pct"]["context"]["stat_scope"] == "game"


def test_nfl_schedule_normalizes_venue_roof_surface_and_weather_context():
    rows = data_sources.normalize_nfl_rows("schedules", [{
        "game_id": "2026_16_GB_CHI", "season": "2026", "week": "16",
        "gameday": "2026-12-19", "away_team": "GB", "home_team": "CHI",
        "away_score": "24", "home_score": "20", "season_type": "REG",
        "game_type": "REG", "stadium": "Soldier Field", "location": "Chicago, IL",
        "roof": "outdoors", "surface": "grass", "temp": "28", "wind": "17",
        "div_game": "1",
    }], observed_at="2026-12-20T04:00:00+00:00")
    event_rows = {row["metric"]: row for row in rows if row["entity_type"] == "event"}
    assert event_rows["game_roof"]["value_text"] == "outdoors"
    assert event_rows["game_surface"]["value_text"] == "grass"
    assert event_rows["game_temperature"]["value_number"] == 28
    assert event_rows["game_wind"]["value_number"] == 17
    assert event_rows["game_status"]["context"]["stadium"] == "Soldier Field"
    home_score = next(row for row in rows if row["metric"] == "home_score")
    assert home_score["context"]["opponent_team"] == "GB"
    assert home_score["context"]["home_away"] == "home"


def test_nfl_injury_rows_normalize_player_status_and_provenance():
    rows = data_sources.normalize_nfl_rows("injuries", [{
        "gsis_id": "player-1", "full_name": "Example Player", "team": "GB",
        "position": "QB", "report_status": "Questionable",
        "practice_status": "Limited", "season": "2026", "week": "16",
    }], observed_at="2026-12-19T12:00:00+00:00")
    by_metric = {row["metric"]: row for row in rows}
    assert by_metric["injury_status"]["value_text"] == "Questionable"
    assert by_metric["practice_status"]["value_text"] == "Limited"
    assert by_metric["injury_status"]["entity_id"] == "player-1"
    assert by_metric["injury_status"]["source"] == "nflverse"


def test_nfl_play_by_play_normalizes_red_zone_and_goal_line_opportunities():
    rows = data_sources.normalize_nfl_rows("play_by_play", [
        {"season": 2026, "week": 12, "game_id": "2026_12_GB_CHI",
         "game_date": None, "posteam": "GB", "defteam": "CHI", "yardline_100": 18,
         "goal_to_go": 0, "pass_attempt": "TRUE", "receiver_player_id": "WR1",
         "receiver_player_name": "Wide Receiver"},
        {"season": 2026, "week": 12, "game_id": "2026_12_GB_CHI", "game_date": "2026-11-29",
         "posteam": "GB", "defteam": "CHI", "yardline_100": 4,
         "goal_to_go": 1, "pass_attempt": 1, "receiver_player_id": "WR1",
         "receiver_player_name": "Wide Receiver"},
        {"season": 2026, "week": 12, "game_id": "2026_12_GB_CHI", "game_date": "2026-11-29",
         "posteam": "GB", "defteam": "CHI", "yardline_100": 2,
         "goal_to_go": 1, "rush_attempt": "yes", "rusher_player_id": "RB1",
         "rusher_player_name": "Running Back"},
        {"season": 2026, "week": 12, "game_id": "2026_12_GB_CHI", "game_date": "2026-11-29",
         "posteam": "GB", "defteam": "CHI", "yardline_100": 30,
         "goal_to_go": 0, "pass_attempt": 1, "receiver_player_id": "WR1",
         "receiver_player_name": "Wide Receiver"},
        {"season": 2026, "week": 12, "game_id": "2026_12_GB_CHI", "game_date": "2026-11-29",
         "posteam": "GB", "defteam": "CHI", "yardline_100": 3,
         "goal_to_go": "1.0", "pass_attempt": 1, "receiver_player_id": "WR1",
         "receiver_player_name": "Wide Receiver"},
    ], observed_at="2026-12-20T12:00:00+00:00")
    values = {(row["entity_id"], row["metric"]): row["value_number"] for row in rows}
    assert values[("WR1", "red_zone_targets")] == 3
    assert values[("WR1", "inside_5_targets")] == 2
    assert values[("WR1", "goal_to_go_targets")] == 2
    assert values[("RB1", "red_zone_carries")] == 1
    assert values[("RB1", "inside_5_carries")] == 1
    assert values[("RB1", "goal_to_go_carries")] == 1
    assert all(row["context"]["stat_scope"] == "game" for row in rows)
    coverage = next(row for row in rows if row["metric"] == "play_by_play_coverage")
    assert coverage["entity_type"] == "event"
    assert coverage["value_number"] == 1
    assert coverage["context"]["source_rows_seen"] == 5
    assert coverage["context"]["rows_with_game_date"] == 4
    assert coverage["context"]["rows_missing_game_date"] == 1
    assert coverage["context"]["game_dates_seen"] == ["2026-11-29"]
    assert "not complete game coverage" in coverage["context"]["coverage_semantics"]
    assert all(row["event_start_at"].isoformat().startswith("2026-11-29") for row in rows)


def test_nfl_player_stats_normalize_numeric_metrics():
    rows = data_sources.normalize_nfl_rows("player_stats", [{
        "gsis_id": "player-2", "player_display_name": "Receiver",
        "recent_team": "GB", "position": "WR", "season": "2026",
        "week": "16", "receptions": "7", "receiving_yards": "92",
        "player_id": "player-2",
    }], observed_at="2026-12-19T12:00:00+00:00")
    metrics = {row["metric"]: row["value_number"] for row in rows}
    assert metrics["receptions"] == 7
    assert metrics["receiving_yards"] == 92
    bad_rows = data_sources.normalize_nfl_rows("player_stats", [{
        "gsis_id": "player-3", "player_display_name": "Bad Data",
        "recent_team": "GB", "season": "2026", "week": "16",
        "game_id": "2026_16_GB_CHI", "receiving_yards": "inf",
    }])
    assert bad_rows == []


def test_nhl_scoreboard_normalizes_game_state_and_team_scores():
    payload = {
        "currentDate": "2026-12-19",
        "games": [{
            "id": 2026020999, "gameState": "LIVE",
            "startTimeUTC": "2026-12-19T23:00:00Z",
            "awayTeam": {"abbrev": "CHI", "name": {"default": "Chicago"}, "score": 2},
            "homeTeam": {"abbrev": "MIN", "name": {"default": "Minnesota"}, "score": 3},
        }],
    }
    rows = data_sources.normalize_nhl_scoreboard(payload, "2026-12-19T23:30:00Z")
    metrics = {(row["entity_type"], row["entity_id"], row["metric"]): row for row in rows}
    assert metrics[("event", "2026020999", "game_status")]["value_text"] == "LIVE"
    assert metrics[("team", "CHI", "away_score")]["value_number"] == 2
    assert metrics[("team", "MIN", "home_score")]["value_number"] == 3


def test_nfl_refresh_is_protected_and_persists_injury_observations(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    monkeypatch.setattr(main_module, "nflverse_data", lambda resource, season: {
        "provider": "nflverse", "source_url": "https://example.test/injuries.csv",
        "checked_at": "2026-12-19T12:00:00+00:00",
        "data": [{
            "gsis_id": "p-123", "full_name": "Test QB", "team": "GB",
            "position": "QB", "report_status": "Questionable", "season": "2026", "week": "16",
        }],
    })
    response = client.post(
        "/api/data/pro/nfl/injuries/refresh",
        params={"season": 2026},
        headers={"X-Import-Key": "edgewise-test-key"},
    )
    assert response.status_code == 200
    assert response.json()["observations_inserted"] == 1


def test_nhl_refresh_is_protected_and_persists_score_observations(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    monkeypatch.setattr(main_module, "nhl_data", lambda resource, date_value, game_id, team, player_id: {
        "provider": "nhl_web_api", "source_url": "https://example.test/score",
        "checked_at": "2026-12-19T23:30:00+00:00",
        "data": {
            "currentDate": "2026-12-19",
            "games": [{
                "id": 2026020999, "gameState": "LIVE",
                "startTimeUTC": "2026-12-19T23:00:00Z",
                "awayTeam": {"abbrev": "CHI", "name": {"default": "Chicago"}, "score": 2},
                "homeTeam": {"abbrev": "MIN", "name": {"default": "Minnesota"}, "score": 3},
            }],
        },
    })
    response = client.post(
        "/api/data/pro/nhl/score/refresh",
        params={"date": "2026-12-19"},
        headers={"X-Import-Key": "edgewise-test-key"},
    )
    assert response.status_code == 200
    assert response.json()["observations_inserted"] == 3


def test_priority_refresh_requires_import_secret(monkeypatch):
    monkeypatch.delenv("HISTORICAL_IMPORT_KEY", raising=False)
    response = client.post("/api/data/pro/nhl/score/refresh", params={"date": "2026-12-19"})
    assert response.status_code == 503


def test_ncaab_game_boxscore_uses_game_id_route(monkeypatch):
    captured = {}
    def fake_json(url):
        captured["url"] = url
        return {"boxscore": {}}
    monkeypatch.setattr(data_sources, "_get_json", fake_json)
    data_sources.ncaa_basketball_data("boxscore", game_id=6459218)
    assert captured["url"].endswith("/game/6459218/boxscore")


def test_ncaab_stats_requires_valid_category_path(monkeypatch):
    captured = {}
    def fake_json(url):
        captured["url"] = url
        return {}
    monkeypatch.setattr(data_sources, "_get_json", fake_json)
    data_sources.ncaa_basketball_data("stats", season=2026, stat_path="individual/20")
    assert captured["url"].endswith("/stats/basketball-men/d1/current/individual/20")
    with pytest.raises(ValueError):
        data_sources.ncaa_basketball_data("stats", stat_path="../invalid")


def test_ncaab_scoreboard_normalizer_handles_nested_games_and_scores():
    payload = {
        "games": [{
            "game": {
                "gameID": 99123, "gameState": "Final",
                "startDate": "2026-12-19T20:00:00Z",
                "away": {"teamId": 12, "names": {"full": "Away University"}, "score": "68"},
                "home": {"teamId": 34, "names": {"full": "Home College"}, "score": "72"},
            }
        }]
    }
    rows = data_sources.normalize_ncaab_scoreboard(payload, "2026-12-20T01:00:00Z")
    by_metric = {(row["entity_type"], row["entity_id"], row["metric"]): row for row in rows}
    assert by_metric[("event", "99123", "game_status")]["value_text"] == "Final"
    assert by_metric[("team", "12", "away_score")]["value_number"] == 68
    assert by_metric[("team", "34", "home_score")]["value_number"] == 72


def test_ncaab_refresh_is_protected_and_persists_scoreboard(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    monkeypatch.setattr(main_module, "ncaa_basketball_data", lambda resource, date_value, season, game_id, stat_path=None: {
        "provider": "ncaa_api", "source_url": "https://example.test/scoreboard",
        "checked_at": "2026-12-20T01:00:00+00:00",
        "data": {"games": [{
            "gameID": 99123, "gameState": "Final",
            "startDate": "2026-12-19T20:00:00Z",
            "away": {"teamId": 12, "names": {"full": "Away University"}, "score": "68"},
            "home": {"teamId": 34, "names": {"full": "Home College"}, "score": "72"},
        }]},
    })
    response = client.post(
        "/api/data/pro/ncaab/scoreboard/refresh",
        params={"date": "2026-12-19"},
        headers={"X-Import-Key": "edgewise-test-key"},
    )
    assert response.status_code == 200
    assert response.json()["observations_inserted"] == 3


def test_elo_rating_engine_updates_from_final_scores_only():
    from types import SimpleNamespace
    def observation(event, metric, entity_id, name, value, observed):
        return SimpleNamespace(
            event_key=event, metric=metric, entity_id=entity_id,
            entity_name=name, value_text=value if metric == "game_status" else None,
            value_number=value if metric != "game_status" else None,
            observed_at=datetime.fromisoformat(observed),
            event_start_at=datetime.fromisoformat(observed),
        )
    rows = []
    for event, home, away, hs, aws, day in [
        ("g1", "A", "B", 100, 80, "2026-01-01T00:00:00+00:00"),
        ("g2", "A", "C", 90, 85, "2026-01-02T00:00:00+00:00"),
        ("g3", "B", "C", 70, 75, "2026-01-03T00:00:00+00:00"),
    ]:
        rows.extend([
            observation(event, "game_status", event, event, "Final", day),
            observation(event, "home_score", home, home, hs, day),
            observation(event, "away_score", away, away, aws, day),
        ])
    rows.extend([
        observation("future", "game_status", "future", "future", "Scheduled", "2026-01-04T00:00:00+00:00"),
        observation("future", "home_score", "A", "A", 0, "2026-01-04T00:00:00+00:00"),
        observation("future", "away_score", "B", "B", 0, "2026-01-04T00:00:00+00:00"),
    ])
    result = main_module.calculate_elo_ratings(rows)
    assert result["games_included"] == 3
    assert result["teams_rated"] == 3
    ratings = {team["team_id"]: team["elo"] for team in result["teams"]}
    assert ratings["A"] > ratings["B"]
    assert ratings["A"] > ratings["C"]


def test_matchup_analysis_compares_elo_to_no_vig_prices_only_with_history():
    from app.models import DataObservation
    db = TestingSessionLocal()
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)
    for index in range(6):
        event = f"ncaab:test-{index}"
        start = base + timedelta(days=index)
        db.add_all([
            DataObservation(
                sport="ncaab", league="NCAA", event_key=event,
                event_start_at=start, entity_type="event", entity_id=str(index),
                entity_name="Team A vs Team B", metric="game_status",
                value_text="Final", source="test", source_record_id=f"{event}:status",
                observed_at=start, context={},
            ),
            DataObservation(
                sport="ncaab", league="NCAA", event_key=event,
                event_start_at=start, entity_type="team", entity_id="A",
                entity_name="Team A", metric="home_score", value_number=78 + index,
                unit="points", source="test", source_record_id=f"{event}:home",
                observed_at=start, context={},
            ),
            DataObservation(
                sport="ncaab", league="NCAA", event_key=event,
                event_start_at=start, entity_type="team", entity_id="B",
                entity_name="Team B", metric="away_score", value_number=60 + index,
                unit="points", source="test", source_record_id=f"{event}:away",
                observed_at=start, context={},
            ),
        ])
    db.commit()
    db.close()
    response = client.get("/api/analysis/matchup", params={
        "sport": "ncaab", "home_team_id": "A", "away_team_id": "B",
        "home_odds_american": -110, "away_odds_american": -110,
        "event_start_at": (base + timedelta(days=10)).isoformat(),
    })
    assert response.status_code == 200
    result = response.json()
    assert result["eligible_for_pick_ranking"] is False
    assert result["research_ready"] is True
    assert "probabilities_not_yet_calibrated" in result["ranking_blockers"]
    assert result["market"]["overround_percent"] > 0
    assert result["home_team"]["model_win_probability_percent"] > 50
    assert result["home_team"]["history_status"] == "sufficient_sample"
    assert result["home_team"]["last_five_games"] == 5
    assert result["home_team"]["last_game_at"] is not None
    assert result["home_team"]["days_since_last_game"] == 5.0
    assert result["away_team"]["days_since_last_game"] == 5.0
    assert result["history_coverage"]["rest_gap_days_home_minus_away"] == 0.0
    assert result["history_coverage"]["both_teams_meet_minimum"] is True
    assert result["history_coverage"]["limiting_team"] is None
    assert result["estimated_edge_percentage_points"] is not None


def test_matchup_analysis_will_not_rank_with_insufficient_history():
    response = client.get("/api/analysis/matchup", params={
        "sport": "nhl", "home_team_id": "CHI", "away_team_id": "MIN",
        "home_odds_american": -115, "away_odds_american": -105,
        "event_start_at": future_time(),
    })
    assert response.status_code == 200
    result = response.json()
    assert result["eligible_for_pick_ranking"] is False
    assert result["status"] == "insufficient_history_or_market_prices"
    assert result["home_team"]["games_played"] == 0
    assert result["away_team"]["games_played"] == 0
    assert result["home_team"]["history_status"] == "insufficient_sample"
    assert result["away_team"]["history_status"] == "insufficient_sample"
    assert result["history_coverage"]["both_teams_meet_minimum"] is False
    assert result["history_coverage"]["limiting_team"] == "both"
    assert result["home_team"]["model_win_probability_percent"] is None
    assert result["away_team"]["model_win_probability_percent"] is None
    assert result["estimated_edge_percentage_points"] is None


def test_nfl_roster_rows_normalize_public_player_context():
    rows = data_sources.normalize_nfl_rows("rosters", [{
        "gsis_id": "player-9", "player_display_name": "Test Running Back",
        "team": "CHI", "position": "RB", "status": "ACT",
        "jersey_number": "29", "season": "2026",
    }], observed_at="2026-12-19T12:00:00+00:00")
    values = {row["metric"]: row["value_text"] for row in rows}
    assert values["roster_position"] == "RB"
    assert values["roster_status"] == "ACT"
    assert values["roster_team"] == "CHI"
    assert all(row["entity_name"] == "Test Running Back" for row in rows)


def test_nhl_skater_and_goalie_leaders_normalize_player_metrics():
    skaters = data_sources.normalize_nhl_leaders({
        "data": [{
            "playerId": 8478402,
            "firstName": {"default": "Connor"},
            "lastName": {"default": "McDavid"},
            "teamAbbrev": "EDM",
            "goals": 24, "assists": 38, "points": 62, "gamesPlayed": 40,
        }]
    }, "skater_leaders", "2026-12-19T12:00:00+00:00")
    metrics = {row["metric"]: row["value_number"] for row in skaters}
    assert metrics["goals"] == 24
    assert metrics["assists"] == 38
    assert metrics["gamesplayed"] == 40
    assert all(row["entity_name"] == "Connor McDavid" for row in skaters)
    assert all(row["context"]["team"] == "EDM" for row in skaters)

    goalies = data_sources.normalize_nhl_leaders({
        "goalies": [{
            "playerId": 8476883, "name": "Example Goalie",
            "teamAbbrev": "CHI", "savePctg": 0.915, "wins": 12,
        }]
    }, "goalie_leaders")
    assert {row["metric"]: row["value_number"] for row in goalies}["savepctg"] == 0.915


def test_nhl_leader_refresh_is_protected_and_persists_stats(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    monkeypatch.setattr(main_module, "nhl_data", lambda resource, date_value, game_id, team, player_id: {
        "provider": "nhl_web_api", "source_url": "https://example.test/leaders",
        "checked_at": "2026-12-19T12:00:00+00:00",
        "data": {"data": [{
            "playerId": 8478402, "firstName": {"default": "Connor"},
            "lastName": {"default": "McDavid"}, "teamAbbrev": "EDM",
            "goals": 24, "assists": 38,
        }]},
    })
    response = client.post(
        "/api/data/pro/nhl/skater_leaders/refresh",
        headers={"X-Import-Key": "edgewise-test-key"},
    )
    assert response.status_code == 200
    assert response.json()["observations_inserted"] == 2


def test_ncaab_stats_normalizer_handles_team_and_individual_rows():
    teams = data_sources.normalize_ncaab_stats({
        "data": [
            {"teamId": 100, "teamName": "Example University", "ppg": "82.4", "rebounds": "38.1"},
        ]
    }, "team/28", 2026, "2026-12-19T12:00:00+00:00")
    assert {row["metric"]: row["value_number"] for row in teams} == {"ppg": 82.4, "rebounds": 38.1}
    assert all(row["entity_type"] == "team" for row in teams)

    players = data_sources.normalize_ncaab_stats({
        "players": [
            {"playerId": 44, "playerName": "Example Guard", "statName": "Points Per Game", "statValue": "21.7"},
        ]
    }, "individual/20", 2026)
    assert players[0]["entity_id"] == "44"
    assert players[0]["entity_name"] == "Example Guard"
    assert players[0]["metric"] == "points_per_game"
    assert players[0]["value_number"] == 21.7

    ranked_players = data_sources.normalize_ncaab_stats({
        "players": [{
            "playerId": 45, "playerName": "Ranked Forward", "statName": "Rebounds Per Game",
            "statValue": "9.2", "rank": 7, "conferenceName": "Big Ten",
            "teamName": "Example State", "position": "F", "gamesPlayed": 18,
            "jerseyNumber": 24,
        }]
    }, "individual/21", 2026)[0]
    assert ranked_players["context"]["rank"] == 7
    assert ranked_players["context"]["conference"] == "Big Ten"
    assert ranked_players["context"]["team"] == "Example State"
    assert ranked_players["context"]["position"] == "F"
    assert ranked_players["context"]["games_played"] == 18
    assert ranked_players["context"]["source_stat_label"] == "Rebounds Per Game"
    assert ranked_players["metric"] == "rebounds_per_game"

    percentage = data_sources.normalize_ncaab_stats({
        "players": [{
            "playerId": 46, "playerName": "Accurate Shooter",
            "statName": "Three Point Percentage", "statValue": "38.7%",
        }]
    }, "individual/8", 2026)[0]
    assert percentage["metric"] == "three_point_percentage"
    assert percentage["value_number"] == 38.7
    assert percentage["unit"] == "%"


def test_ncaab_stats_refresh_requires_category_and_stores_rows(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    monkeypatch.setattr(main_module, "ncaa_basketball_data", lambda resource, date_value, season, game_id, stat_path: {
        "provider": "ncaa_api", "source_url": "https://example.test/ncaastats",
        "checked_at": "2026-12-19T12:00:00+00:00",
        "data": {"data": [{"teamId": 100, "teamName": "Example University", "ppg": "82.4"}]},
    })
    missing = client.post(
        "/api/data/pro/ncaab/stats/refresh",
        headers={"X-Import-Key": "edgewise-test-key"},
    )
    assert missing.status_code == 400
    response = client.post(
        "/api/data/pro/ncaab/stats/refresh",
        params={"season": 2026, "stat_path": "team/28"},
        headers={"X-Import-Key": "edgewise-test-key"},
    )
    assert response.status_code == 200
    assert response.json()["observations_inserted"] == 1


def test_ncaab_current_stats_and_category_discovery_routes(monkeypatch):
    captured = []
    def fake_json(url):
        captured.append(url)
        return {"categories": []}
    monkeypatch.setattr(data_sources, "_get_json", fake_json)
    data_sources.ncaa_basketball_data("stats", season=2026, stat_path="team/28")
    data_sources.ncaa_basketball_data("stat_categories")
    assert captured[0].endswith("/stats/basketball-men/d1/current/team/28")
    assert captured[1].endswith("/stats/basketball-men/d1")


def test_nfl_weekly_team_stats_normalize_team_metrics():
    rows = data_sources.normalize_nfl_rows("team_stats", [{
        "team": "GB", "season": "2026", "week": "16", "game_id": "2026_16_CHI_GB",
        "total_yards": "390", "passing_yards": "260", "rushing_yards": "130",
    }], observed_at="2026-12-19T12:00:00+00:00")
    metrics = {row["metric"]: row for row in rows}
    assert {key: row["value_number"] for key, row in metrics.items()} == {
        "total_yards": 390, "passing_yards": 260, "rushing_yards": 130
    }
    assert all(row["entity_type"] == "team" and row["entity_id"] == "GB" for row in rows)
    assert all(row["event_key"] == "nfl:2026_16_CHI_GB" for row in rows)
    assert all(row["context"]["stat_scope"] == "game" for row in rows)


def test_nflverse_team_stats_uses_official_weekly_release(monkeypatch):
    captured = {}
    def fake_rows(url):
        captured["url"] = url
        return [{"team": "GB", "total_yards": "390"}]
    monkeypatch.setattr(data_sources, "_get_csv_rows", fake_rows)
    result = data_sources.nflverse_data("team_stats", 2026)
    assert "stats_team_week_2026.csv" in captured["url"]
    assert result["row_count"] == 1


def test_observation_refresh_updates_latest_value_without_duplicate_rows(monkeypatch):
    from app.models import DataObservation
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    first = {
        "sport": "nfl", "league": "NFL", "entity_type": "player",
        "entity_id": "p-44", "entity_name": "Test Player",
        "metric": "receiving_yards", "value_number": 55,
        "source": "nflverse", "source_record_id": "p-44:2026:16:receiving_yards",
        "observed_at": "2026-12-19T10:00:00+00:00", "context": {"week": 16},
    }
    headers = {"X-Import-Key": "edgewise-test-key"}
    created = client.post("/api/data/observations/import", json={"observations": [first]}, headers=headers)
    assert created.status_code == 201
    assert created.json()["imported"] == 1

    updated = {**first, "value_number": 78, "observed_at": "2026-12-19T11:00:00+00:00"}
    refreshed = client.post("/api/data/observations/import", json={"observations": [updated]}, headers=headers)
    assert refreshed.status_code == 201
    assert refreshed.json()["imported"] == 0
    assert refreshed.json()["existing_records_refreshed_or_updated"] == 1

    db = TestingSessionLocal()
    assert db.query(DataObservation).filter_by(source_record_id=first["source_record_id"]).count() == 1
    db.close()
    current = client.get("/api/data/observations", params={"sport": "nfl", "entity_id": "p-44"})
    assert current.status_code == 200
    assert current.json()[0]["value_number"] == 78


def test_espn_odds_normalizer_extracts_moneyline_spread_and_total():
    payload = {"items": [{
        "provider": {"name": "DraftKings"},
        "details": "CHI -3.5", "spread": -3.5, "overUnder": 44.5,
        "overOdds": -110, "underOdds": -105,
        "homeTeamOdds": {"moneyLine": -150, "spreadOdds": -110},
        "awayTeamOdds": {"moneyLine": 130, "spreadOdds": -110},
    }]}
    rows = data_sources.normalize_espn_odds(
        payload, "nfl", "401999999", home_team="GB", away_team="CHI",
        event_start_at="2026-12-20T18:00:00+00:00",
        observed_at="2026-12-19T12:00:00+00:00",
    )
    by_key = {(row["market_type"], row["selection"]): row for row in rows}
    assert by_key[("moneyline", "GB")]["odds_american"] == -150
    assert by_key[("moneyline", "CHI")]["odds_american"] == 130
    assert by_key[("spread", "CHI")]["line_value"] == -3.5
    assert by_key[("spread", "GB")]["line_value"] == 3.5
    assert by_key[("total", "Over")]["line_value"] == 44.5
    assert by_key[("total", "Under")]["odds_american"] == -105
    assert all(row["source"] == "espn_public_data" for row in rows)


def test_espn_quote_identity_is_stable_and_price_changes_appear_in_market_movement():
    from app.models import MarketOddsSnapshot

    now = datetime.now(timezone.utc)
    event_start = now + timedelta(days=1)
    payloads = [
        ({"items": [{
            "provider": {"name": "DraftKings"},
            "homeTeamOdds": {"moneyLine": -150},
            "awayTeamOdds": {"moneyLine": 130},
        }]}, now - timedelta(hours=2)),
        ({"items": [{
            "provider": {"name": "DraftKings"},
            "homeTeamOdds": {"moneyLine": -135},
            "awayTeamOdds": {"moneyLine": 130},
        }]}, now - timedelta(hours=1)),
    ]
    normalized = [
        data_sources.normalize_espn_odds(
            payload, "nfl", "401movementtest", "GB", "CHI",
            event_start.isoformat(), observed.isoformat(),
        )
        for payload, observed in payloads
    ]
    first_home = next(row for row in normalized[0] if row["selection"] == "GB")
    second_home = next(row for row in normalized[1] if row["selection"] == "GB")
    assert first_home["source_record_id"] == second_home["source_record_id"]

    with TestingSessionLocal() as db:
        inserted_first, _ = main_module.persist_market_odds(db, normalized[0])
        inserted_second, refreshed_second = main_module.persist_market_odds(db, normalized[1])
        assert inserted_first == 2
        assert inserted_second == 1
        assert refreshed_second == 1

    response = client.get(
        "/api/odds/movement",
        params={"event_key": "espn:nfl:nfl:401movementtest"},
    )
    assert response.status_code == 200
    movement = next(item for item in response.json()["movements"] if item["selection"] == "GB")
    assert movement["snapshots"] == 2
    assert movement["opening_odds_american"] == -150
    assert movement["current_odds_american"] == -135
    assert movement["price_changed"] is True


def test_espn_event_odds_adapter_dereferences_provider_items(monkeypatch):
    urls = []
    def fake_json(url):
        urls.append(url)
        if url.endswith("/odds"):
            return {"items": [{"$ref": "http://sports.core.api.espn.com/provider/41"}]}
        return {"provider": {"name": "DraftKings"}, "homeTeamOdds": {"moneyLine": -110}}
    monkeypatch.setattr(data_sources, "_get_json", fake_json)
    result = data_sources.espn_event_odds("ncaab", "401123456")
    assert result["data"]["items"][0]["provider"]["name"] == "DraftKings"
    assert urls[0].startswith("https://sports.core.api.espn.com/v2/sports/basketball/leagues/mens-college-basketball")
    assert urls[1].startswith("https://sports.core.api.espn.com/provider/41")


def test_espn_odds_refresh_persists_and_lists_market_quotes(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    monkeypatch.setattr(main_module, "espn_event_odds", lambda sport, event_id: {
        "provider": "espn_public_data", "source_url": "https://example.test/odds",
        "checked_at": "2026-12-19T12:00:00+00:00",
        "data": {"items": [{
            "provider": {"name": "DraftKings"},
            "homeTeamOdds": {"moneyLine": -150},
            "awayTeamOdds": {"moneyLine": 130},
        }]},
    })
    response = client.post(
        "/api/data/espn/nfl/odds/401999999/refresh",
        params={"home_team": "GB", "away_team": "CHI", "event_start_at": "2026-12-20T18:00:00+00:00"},
        headers={"X-Import-Key": "edgewise-test-key"},
    )
    assert response.status_code == 200
    assert response.json()["quotes_inserted"] == 2
    quotes = client.get("/api/odds", params={"sport": "nfl", "event_key": "espn:nfl:nfl:401999999"})
    assert quotes.status_code == 200
    assert len(quotes.json()) == 2
    assert {row["selection"] for row in quotes.json()} == {"GB", "CHI"}


def test_espn_odds_refresh_requires_secret(monkeypatch):
    monkeypatch.delenv("HISTORICAL_IMPORT_KEY", raising=False)
    response = client.post("/api/data/espn/nhl/odds/401999999/refresh")
    assert response.status_code == 503


def test_batch_espn_odds_refresh_skips_completed_and_stores_upcoming(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    monkeypatch.setattr(main_module, "espn_scoreboard", lambda sport, date_value: {
        "data": {"events": [
            {"id": "401111111", "date": "2026-12-20T18:00:00Z",
             "status": {"type": {"completed": False}},
             "competitions": [{"competitors": [
                 {"homeAway": "home", "team": {"abbreviation": "GB"}},
                 {"homeAway": "away", "team": {"abbreviation": "CHI"}},
             ]}]},
            {"id": "401111112", "date": "2026-12-19T18:00:00Z",
             "status": {"type": {"completed": True}},
             "competitions": [{"competitors": []}]},
        ]}
    })
    monkeypatch.setattr(main_module, "espn_event_odds", lambda sport, event_id: {
        "provider": "espn_public_data", "source_url": "https://example.test/odds",
        "checked_at": "2026-12-19T12:00:00+00:00",
        "data": {"items": [{
            "provider": {"name": "DraftKings"},
            "homeTeamOdds": {"moneyLine": -145},
            "awayTeamOdds": {"moneyLine": 125},
        }]},
    })
    response = client.post(
        "/api/data/espn/nfl/odds/refresh",
        params={"date": "2026-12-19", "max_events": 10},
        headers={"X-Import-Key": "edgewise-test-key"},
    )
    assert response.status_code == 200
    result = response.json()
    assert result["events_seen"] == 2
    assert result["events_checked"] == 1
    assert result["quotes_inserted"] == 2
    assert result["events_with_odds"] == 1


def test_batch_espn_odds_refresh_requires_import_secret(monkeypatch):
    monkeypatch.delenv("HISTORICAL_IMPORT_KEY", raising=False)
    response = client.post("/api/data/espn/ncaab/odds/refresh")
    assert response.status_code == 503


def test_data_quality_uses_live_score_and_injury_specific_freshness_limits(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    rows = [
        sample_observation(metric="game_status", source_record_id="live-game-status", value_text="LIVE", value_number=None),
        sample_observation(metric="home_score", source_record_id="live-home-score", value_number=3, value_text=None),
        sample_observation(metric="practice_status", source_record_id="practice-status", value_text="Limited", value_number=None),
    ]
    response = client.post(
        "/api/data/observations/import",
        headers={"X-Import-Key": "test-secret"},
        json={"observations": rows},
    )
    assert response.status_code == 201
    quality = client.get("/api/data/quality").json()
    limits = {row["metric"]: row["freshness_limit_seconds"] for row in quality["groups"]}
    assert limits["game_status"] == 120
    assert limits["home_score"] == 120
    assert limits["practice_status"] == 1800


def test_espn_international_soccer_scoreboard_normalizes_event_and_scores():
    payload = {"events": [{
        "id": "555", "name": "Away FC at Home FC", "date": "2026-12-20T19:00:00Z",
        "competitions": [{
            "status": {"type": {"name": "STATUS_FINAL", "description": "Final", "completed": True}},
            "competitors": [
                {"homeAway": "home", "score": "2", "team": {"id": "10", "displayName": "Home FC", "abbreviation": "HOM"}},
                {"homeAway": "away", "score": "1", "team": {"id": "20", "displayName": "Away FC", "abbreviation": "AWY"}},
            ],
        }],
    }]}
    rows = data_sources.normalize_espn_scoreboard(payload, "soccer", "eng.2", "2026-12-20T20:00:00+00:00")
    assert len(rows) == 3
    assert rows[0]["event_key"] == "espn:soccer:eng.2:555"
    assert rows[0]["value_text"] == "Final"
    assert rows[1]["metric"] == "home_score" and rows[1]["value_number"] == 2
    assert rows[2]["metric"] == "away_score" and rows[2]["value_number"] == 1


def test_espn_global_league_catalog_and_scoreboard_route(monkeypatch):
    assert "eng.2" in data_sources.ESPN_SOCCER_LEAGUES
    assert "ahl" in data_sources.ESPN_OTHER_LEAGUES["hockey"]
    assert "euroleague" in data_sources.ESPN_OTHER_LEAGUES["basketball"]
    monkeypatch.setattr(main_module, "espn_league_scoreboard", lambda sport, league, date_value: {
        "provider": "espn_public_data", "sport": sport, "league": league,
        "checked_at": "2026-12-20T20:00:00+00:00", "source_url": "https://example.test",
        "data": {"events": [{"id": "555"}]},
    })
    response = client.get("/api/data/espn/soccer/eng.2/scoreboard", params={"date": "2026-12-20"})
    assert response.status_code == 200
    assert response.json()["league"] == "eng.2"


def test_espn_global_league_refresh_persists_normalized_rows(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    monkeypatch.setattr(main_module, "espn_league_scoreboard", lambda sport, league, date_value: {
        "provider": "espn_public_data", "sport": sport, "league": league,
        "checked_at": "2026-12-20T20:00:00+00:00", "source_url": "https://example.test",
        "data": {"events": [{
            "id": "555", "date": "2026-12-20T19:00:00Z",
            "competitions": [{"status": {"type": {"description": "Final", "completed": True}},
                "competitors": [
                    {"homeAway": "home", "score": "2", "team": {"id": "10", "displayName": "Home FC"}},
                    {"homeAway": "away", "score": "1", "team": {"id": "20", "displayName": "Away FC"}},
                ]}],
        }]},
    })
    response = client.post(
        "/api/data/espn/soccer/eng.2/scoreboard/refresh",
        headers={"X-Import-Key": "edgewise-test-key"},
    )
    assert response.status_code == 200
    assert response.json()["observations_inserted"] == 3


def test_espn_international_soccer_odds_normalizer_uses_league_identity():
    payload = {"items": [{
        "provider": {"name": "Example Book"},
        "homeTeamOdds": {"moneyLine": "125", "spreadOdds": "-110"},
        "awayTeamOdds": {"moneyLine": "-145", "spreadOdds": "-110"},
        "details": "Home FC -0.5", "spread": 0.5,
        "overUnder": 2.5, "overOdds": "-105", "underOdds": "-115",
    }]}
    quotes = data_sources.normalize_espn_odds(
        payload, "soccer", "777", "Home FC", "Away FC",
        "2026-12-21T18:00:00+00:00", "2026-12-20T12:00:00+00:00", "eng.2",
    )
    assert len(quotes) == 6
    assert all(row["league"] == "eng.2" for row in quotes)
    assert all(row["event_key"] == "espn:soccer:eng.2:777" for row in quotes)
    assert {row["market_type"] for row in quotes} == {"moneyline", "spread", "total"}


def test_espn_global_event_odds_route_normalizes_quotes(monkeypatch):
    monkeypatch.setattr(main_module, "espn_league_event_odds", lambda sport, league, event_id: {
        "provider": "espn_public_data", "sport": sport, "league": league,
        "checked_at": "2026-12-20T12:00:00+00:00", "source_url": "https://example.test",
        "data": {"items": [{
            "provider": {"name": "Example Book"},
            "homeTeamOdds": {"moneyLine": "125"},
            "awayTeamOdds": {"moneyLine": "-145"},
        }]},
    })
    response = client.get(
        "/api/data/espn/soccer/eng.2/odds/777",
        params={"home_team": "Home FC", "away_team": "Away FC"},
    )
    assert response.status_code == 200
    assert response.json()["normalized_quotes"][0]["league"] == "eng.2"


def test_league_edge_scan_ranks_segments_and_enforces_sample_gate():
    from app.models import HistoricalMarketOutcome
    db = TestingSessionLocal()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index in range(12):
        db.add(HistoricalMarketOutcome(
            event_key=f"lower-league-{index}", sport="soccer", league="England League Two",
            event_start_at=start + timedelta(days=index), market_type="moneyline",
            market_name="Match Result", selection="Home", line_value=None,
            odds_american=120, result="win" if index < 8 else "loss",
            bookmaker="TestBook", is_closing_line=True,
        ))
    for index in range(3):
        db.add(HistoricalMarketOutcome(
            event_key=f"ncaab-small-{index}", sport="ncaab", league="NCAA D-I",
            event_start_at=start + timedelta(days=index), market_type="spread",
            market_name="Point Spread", selection="Home -3.5", line_value=-3.5,
            odds_american=-110, result="win", bookmaker="TestBook", is_closing_line=True,
        ))
    db.commit()
    db.close()
    response = client.get("/api/backtest/league-edge-scan", params={"min_bets": 10})
    assert response.status_code == 200
    data = response.json()
    lower = next(item for item in data["segments"] if item["league"] == "England League Two")
    small = next(item for item in data["segments"] if item["league"] == "NCAA D-I")
    assert lower["sample_gate_passed"] is True
    assert lower["roi_percent"] == 46.67
    assert lower["net_profit"] == 56.0
    assert lower["win_rate_95_ci_low_percent"] < lower["win_rate_percent"]
    assert lower["training"]["bets_tested"] == 8
    assert lower["holdout"]["bets_tested"] == 4
    assert lower["holdout"]["wins"] == 0
    assert lower["holdout"]["losses"] == 4
    assert lower["holdout_gate_passed"] is False
    assert lower["candidate_for_replication"] is False
    assert lower["validation_status"] == "insufficient_holdout_sample"
    assert small["sample_gate_passed"] is False


def test_league_edge_scan_keeps_selections_and_lines_separate():
    from app.models import HistoricalMarketOutcome
    db = TestingSessionLocal()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index in range(12):
        db.add(HistoricalMarketOutcome(
            event_key=f"totals-{index}", sport="ncaab", league="NCAA D-I",
            event_start_at=start + timedelta(days=index), market_type="total",
            market_name="Game Total", selection="Over", line_value=140.5,
            odds_american=-110, result="win" if index < 8 else "loss",
            bookmaker="TestBook", is_closing_line=True,
        ))
        db.add(HistoricalMarketOutcome(
            event_key=f"totals-{index}", sport="ncaab", league="NCAA D-I",
            event_start_at=start + timedelta(days=index), market_type="total",
            market_name="Game Total", selection="Under", line_value=145.5,
            odds_american=-110, result="loss" if index < 8 else "win",
            bookmaker="TestBook", is_closing_line=True,
        ))
    db.commit()
    db.close()
    response = client.get("/api/backtest/league-edge-scan", params={"min_bets": 10})
    assert response.status_code == 200
    segments = [item for item in response.json()["segments"] if item["league"] == "NCAA D-I"]
    assert len(segments) == 2
    assert {(item["selection"], item["line_value"]) for item in segments} == {
        ("Over", 140.5), ("Under", 145.5)
    }
    assert all(item["bets_tested"] == 12 for item in segments)
    assert sorted(item["roi_percent"] for item in segments) == [-36.36, 27.27]


def test_elo_ratings_exclude_games_at_or_after_pregame_cutoff():
    from app.models import DataObservation
    cutoff = datetime(2026, 12, 20, 20, 0, tzinfo=timezone.utc)
    db = TestingSessionLocal()
    for event, start, home_score, away_score in [
        ("past-game", cutoff - timedelta(days=1), 3, 1),
        ("target-game", cutoff, 0, 5),
        ("future-game", cutoff + timedelta(days=1), 0, 7),
        ("late-imported-game", cutoff - timedelta(days=2), 9, 0),
    ]:
        db.add_all([
            DataObservation(sport="nhl", league="NHL", event_key=event, event_start_at=start,
                entity_type="event", entity_id=event, metric="game_status", value_text="Final",
                source="test", source_record_id=f"{event}:status",
                observed_at=(cutoff + timedelta(hours=1) if event == "late-imported-game" else start + timedelta(hours=3)), context={}),
            DataObservation(sport="nhl", league="NHL", event_key=event, event_start_at=start,
                entity_type="team", entity_id="HOME", entity_name="Home", metric="home_score",
                value_number=home_score, source="test", source_record_id=f"{event}:home",
                observed_at=(cutoff + timedelta(hours=1) if event == "late-imported-game" else start + timedelta(hours=3)), context={}),
            DataObservation(sport="nhl", league="NHL", event_key=event, event_start_at=start,
                entity_type="team", entity_id="AWAY", entity_name="Away", metric="away_score",
                value_number=away_score, source="test", source_record_id=f"{event}:away",
                observed_at=(cutoff + timedelta(hours=1) if event == "late-imported-game" else start + timedelta(hours=3)), context={}),
        ])
    db.commit()
    db.close()
    response = client.get("/api/analysis/team-ratings", params={
        "sport": "nhl", "league": "NHL", "as_of": cutoff.isoformat(),
    })
    assert response.status_code == 200
    data = response.json()
    assert data["games_included"] == 1
    assert data["latest_game_at"] == (cutoff - timedelta(days=1)).isoformat()
    assert data["ratings_as_of"] == cutoff.isoformat()


def test_matchup_requires_event_start_cutoff_to_prevent_future_data_leakage():
    response = client.get("/api/analysis/matchup", params={
        "sport": "nhl", "home_team_id": "HOME", "away_team_id": "AWAY",
    })
    assert response.status_code == 422


def test_soccer_matchup_uses_three_way_probabilities_and_requires_draw_price():
    from app.models import DataObservation
    start = datetime(2026, 12, 10, tzinfo=timezone.utc)
    db = TestingSessionLocal()
    for event, home_score, away_score in [("soccer-draw", 1, 1), ("soccer-home-win", 2, 0)]:
        stamp = start + timedelta(days=1 if event.endswith("draw") else 2)
        db.add_all([
            DataObservation(sport="soccer", league="eng.2", event_key=event, event_start_at=stamp,
                entity_type="event", entity_id=event, metric="game_status", value_text="Final",
                source="test", source_record_id=f"{event}:status", observed_at=stamp + timedelta(hours=3), context={}),
            DataObservation(sport="soccer", league="eng.2", event_key=event, event_start_at=stamp,
                entity_type="team", entity_id="HOME", entity_name="Home FC", metric="home_score",
                value_number=home_score, source="test", source_record_id=f"{event}:home",
                observed_at=stamp + timedelta(hours=3), context={}),
            DataObservation(sport="soccer", league="eng.2", event_key=event, event_start_at=stamp,
                entity_type="team", entity_id="AWAY", entity_name="Away FC", metric="away_score",
                value_number=away_score, source="test", source_record_id=f"{event}:away",
                observed_at=stamp + timedelta(hours=3), context={}),
        ])
    db.commit()
    db.close()
    params = {
        "sport": "soccer", "league": "eng.2", "home_team_id": "HOME", "away_team_id": "AWAY",
        "home_odds_american": 120, "away_odds_american": 220,
        "event_start_at": (start + timedelta(days=10)).isoformat(), "minimum_games": 1,
    }
    without_draw_price = client.get("/api/analysis/matchup", params=params)
    assert without_draw_price.status_code == 200
    first = without_draw_price.json()
    assert first["draw_probability_percent"] == 50.0
    assert first["market"] is None
    with_draw_price = client.get("/api/analysis/matchup", params={**params, "draw_odds_american": 210})
    assert with_draw_price.status_code == 200
    result = with_draw_price.json()
    assert result["market"]["draw_no_vig_probability_percent"] is not None
    assert result["estimated_edge_percentage_points"]["draw_percentage_points"] is not None
    assert result["eligible_for_pick_ranking"] is False
    assert result["research_ready"] is True
    assert "no_untouched_model_holdout_validation" in result["ranking_blockers"]


def test_league_specific_elo_ratings_accept_international_soccer():
    from app.models import DataObservation
    db = TestingSessionLocal()
    start = datetime(2026, 8, 1, tzinfo=timezone.utc)
    for index in range(3):
        event = f"eng2-{index}"
        stamp = start + timedelta(days=index)
        db.add_all([
            DataObservation(sport="soccer", league="eng.2", event_key=event, event_start_at=stamp,
                entity_type="event", entity_id=event, entity_name="Club A v Club B",
                metric="game_status", value_text="Final", source="test", source_record_id=f"{event}:s",
                observed_at=stamp, context={}),
            DataObservation(sport="soccer", league="eng.2", event_key=event, event_start_at=stamp,
                entity_type="team", entity_id="A", entity_name="Club A", metric="home_score",
                value_number=2, unit="goals", source="test", source_record_id=f"{event}:h",
                observed_at=stamp, context={}),
            DataObservation(sport="soccer", league="eng.2", event_key=event, event_start_at=stamp,
                entity_type="team", entity_id="B", entity_name="Club B", metric="away_score",
                value_number=0, unit="goals", source="test", source_record_id=f"{event}:a",
                observed_at=stamp, context={}),
        ])
    db.commit()
    db.close()
    response = client.get("/api/analysis/team-ratings", params={"sport": "soccer", "league": "eng.2"})
    assert response.status_code == 200
    result = response.json()
    assert result["league"] == "eng.2"
    assert result["games_included"] == 3
    assert result["teams_rated"] == 2
    team_a = next(team for team in result["teams"] if team["team_id"] == "A")
    assert team_a["last_five_games"] == 3
    assert team_a["last_five_win_rate_percent"] == 100.0
    assert team_a["last_five_average_point_differential"] == 2.0


def test_sportapi_normalizer_handles_international_hockey_and_soccer():
    hockey = data_sources.normalize_sportapi_scoreboard({
        "data": [{
            "id": 987, "start": "2026-12-20T18:00:00Z", "status": "FT",
            "league": {"slug": "shl", "name": "Swedish Hockey League"},
            "home": {"id": 11, "name": "Home Hockey", "score": 3, "periods": [1, 1, 1]},
            "away": {"id": 22, "name": "Away Hockey", "score": 2, "periods": [0, 1, 1]},
        }]
    }, "hockey", "2026-12-20T20:00:00+00:00")
    assert len(hockey) == 3
    assert hockey[0]["league"] == "shl"
    assert hockey[1]["metric"] == "home_score"
    assert hockey[1]["value_number"] == 3
    assert hockey[2]["value_number"] == 2

    soccer = data_sources.normalize_sportapi_scoreboard({
        "data": [{
            "id": 123, "status": "FT", "league": {"slug": "eng-national-league", "name": "National League"},
            "home": {"id": 1, "name": "Home FC", "score": 1},
            "away": {"id": 2, "name": "Away FC", "score": 1},
        }]
    }, "soccer")
    assert soccer[0]["league"] == "eng-national-league"
    assert soccer[0]["entity_name"] == "Away FC at Home FC"


def test_sportapi_scoreboard_route_uses_server_provider_adapter(monkeypatch):
    monkeypatch.setattr(main_module, "sportapi_scoreboard", lambda sport, date_value, league, timezone_name: {
        "provider": "sportapi_ai", "sport": sport, "league_filter": league,
        "date": date_value, "timezone": timezone_name,
        "checked_at": "2026-12-20T20:00:00+00:00", "source_url": "https://example.test",
        "data": {"data": [{"id": 987}]},
    })
    response = client.get("/api/data/sportapi/hockey/scoreboard", params={
        "date": "2026-12-20", "league": "shl", "tz": "Europe/Stockholm",
    })
    assert response.status_code == 200
    assert response.json()["league_filter"] == "shl"


def test_sportapi_refresh_is_protected_and_persists_rows(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    monkeypatch.setattr(main_module, "sportapi_scoreboard", lambda sport, date_value, league, timezone_name: {
        "provider": "sportapi_ai", "sport": sport, "league_filter": league,
        "date": date_value, "timezone": timezone_name,
        "checked_at": "2026-12-20T20:00:00+00:00", "source_url": "https://example.test",
        "data": {"data": [{
            "id": 987, "start": "2026-12-20T18:00:00Z", "status": "FT",
            "league": {"slug": "shl", "name": "Swedish Hockey League"},
            "home": {"id": 11, "name": "Home Hockey", "score": 3},
            "away": {"id": 22, "name": "Away Hockey", "score": 2},
        }]},
    })
    response = client.post(
        "/api/data/sportapi/hockey/scoreboard/refresh",
        params={"date": "2026-12-20", "league": "shl"},
        headers={"X-Import-Key": "edgewise-test-key"},
    )
    assert response.status_code == 200
    assert response.json()["observations_inserted"] == 3


def test_league_edge_scan_requires_positive_chronological_holdout_to_promote_candidate():
    from app.models import HistoricalMarketOutcome
    db = TestingSessionLocal()
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    for index in range(100):
        db.add(HistoricalMarketOutcome(
            event_key=f"holdout-candidate-{index}", sport="nhl", league="SHL",
            event_start_at=start + timedelta(days=index), market_type="moneyline",
            market_name="Match Winner", selection="Home", line_value=None,
            odds_american=120, result="win" if index % 5 else "loss",
            bookmaker="TestBook", is_closing_line=True,
        ))
    db.commit()
    db.close()
    response = client.get("/api/backtest/league-edge-scan", params={"sport": "nhl", "min_bets": 100})
    assert response.status_code == 200
    segment = response.json()["segments"][0]
    assert segment["training"]["bets_tested"] == 70
    assert segment["holdout"]["bets_tested"] == 30
    assert segment["holdout_gate_passed"] is True
    assert segment["holdout"]["roi_percent"] > 0
    assert segment["average_decimal_odds"] == 2.2
    assert segment["average_implied_probability_percent"] == 45.45
    assert segment["candidate_for_replication"] is True
    assert segment["validation_status"] == "positive_holdout_needs_replication"



def test_league_edge_scan_keeps_all_selections_from_one_event_in_same_split():
    from app.models import HistoricalMarketOutcome
    db = TestingSessionLocal()
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    for index in range(100):
        for side in ("Home", "Away"):
            db.add(HistoricalMarketOutcome(
                event_key=f"same-event-{index}", sport="nhl", league="NHL",
                event_start_at=start + timedelta(days=index), market_type="moneyline",
                market_name="Match Winner", selection=side, line_value=None,
                odds_american=120, result="win" if side == "Home" else "loss",
                bookmaker="TestBook", is_closing_line=True,
            ))
    db.commit()
    db.close()
    response = client.get("/api/backtest/league-edge-scan", params={"sport": "nhl", "min_bets": 100})
    assert response.status_code == 200
    segments = response.json()["segments"]
    assert {item["selection"] for item in segments} == {"Home", "Away"}
    assert all(item["unique_events_tested"] == 100 for item in segments)
    assert all(item["training_unique_events"] == 70 for item in segments)
    assert all(item["holdout_unique_events"] == 30 for item in segments)
    assert all(item["training"]["bets_tested"] == 70 for item in segments)
    assert all(item["holdout"]["bets_tested"] == 30 for item in segments)
    assert all(item["holdout_gate_passed"] is True for item in segments)



def test_player_observation_search_groups_latest_metric_values_by_player():
    from app.models import DataObservation
    db = TestingSessionLocal()
    stamp = datetime(2026, 12, 18, 18, tzinfo=timezone.utc)
    db.add_all([
        DataObservation(sport="basketball", league="ncaab", entity_type="player",
            entity_id="p-1", entity_name="Jordan Example", metric="points_per_game",
            value_number=18.5, unit="points", source="test-feed", source_record_id="p1-ppg-old",
            observed_at=stamp, context={"season": 2026}),
        DataObservation(sport="basketball", league="ncaab", entity_type="player",
            entity_id="p-1", entity_name="Jordan Example", metric="points_per_game",
            value_number=20.2, unit="points", source="test-feed", source_record_id="p1-ppg-new",
            observed_at=stamp + timedelta(hours=1), context={"season": 2026}),
        DataObservation(sport="basketball", league="ncaab", entity_type="player",
            entity_id="p-1", entity_name="Jordan Example", metric="rebounds_per_game",
            value_number=7.1, unit="rebounds", source="test-feed", source_record_id="p1-rpg",
            observed_at=stamp, context={"season": 2026}),
        DataObservation(sport="basketball", league="ncaab", entity_type="player",
            entity_id="p-1", entity_name="Jordan Example", metric="points",
            value_number=18, unit="points", source="test-feed", source_record_id="p1-game1-points",
            event_key="ncaab:game-1", observed_at=stamp,
            context={"stat_scope": "game", "game_date": "2026-12-17"}),
        DataObservation(sport="basketball", league="ncaab", entity_type="player",
            entity_id="p-1", entity_name="Jordan Example", metric="points",
            value_number=24, unit="points", source="test-feed", source_record_id="p1-game2-points",
            event_key="ncaab:game-2", observed_at=stamp + timedelta(days=1),
            context={"stat_scope": "game", "game_date": "2026-12-18"}),
        DataObservation(sport="basketball", league="ncaab", entity_type="team",
            entity_id="t-1", entity_name="Jordan Team", metric="points_per_game",
            value_number=75, unit="points", source="test-feed", source_record_id="team-ppg",
            observed_at=stamp, context={}),
    ])
    db.commit()
    db.close()
    response = client.get("/api/data/players", params={"q": "Jordan", "sport": "basketball"})
    assert response.status_code == 200
    data = response.json()
    assert data["players_found"] == 1
    player = data["players"][0]
    assert player["player_id"] == "p-1"
    assert player["metric_count"] == 2
    ppg = next(metric for metric in player["metrics"] if metric["metric"] == "points_per_game")
    assert ppg["value_number"] == 20.2
    assert ppg["source"] == "test-feed"
    assert player["game_count"] == 2
    assert [game["event_key"] for game in player["game_logs"]] == ["ncaab:game-2", "ncaab:game-1"]
    assert [game["metrics"][0]["value_number"] for game in player["game_logs"]] == [24, 18]
    assert "not zero" in data["data_note"]


def test_player_observation_search_requires_two_characters():
    response = client.get("/api/data/players", params={"q": "a"})
    assert response.status_code == 422


def test_league_edge_scan_can_filter_player_prop_by_player_name():
    db = TestingSessionLocal()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    db.add_all([
        HistoricalMarketOutcome(
            event_key="prop-game-1", sport="basketball", league="NBA",
            event_start_at=start, market_type="player_prop", market_name="player_points",
            selection="Jordan Example over 20.5", line_value=20.5, odds_american=-110,
            result="win", bookmaker="TestBook", is_closing_line=True,
        ),
        HistoricalMarketOutcome(
            event_key="prop-game-2", sport="basketball", league="NBA",
            event_start_at=start + timedelta(days=1), market_type="player_prop", market_name="player_rebounds",
            selection="Casey Sample over 7.5", line_value=7.5, odds_american=-110,
            result="loss", bookmaker="TestBook", is_closing_line=True,
        ),
        HistoricalMarketOutcome(
            event_key="prop-game-3", sport="basketball", league="NBA",
            event_start_at=start + timedelta(days=2), market_type="moneyline", market_name="moneyline",
            selection="Jordan Example team", line_value=None, odds_american=120,
            result="win", bookmaker="TestBook", is_closing_line=True,
        ),
    ])
    db.commit()
    db.close()
    response = client.get("/api/backtest/league-edge-scan", params={
        "market_type": "player_prop", "player_query": "Jordan",
    })
    assert response.status_code == 200
    data = response.json()
    assert data["player_query"] == "Jordan"
    assert data["closing_line_rows_scanned"] == 1
    assert data["segments_found"] == 1
    assert data["segments"][0]["market_type"] == "player_prop"


def test_league_edge_scan_rejects_player_filter_for_non_prop_market():
    response = client.get("/api/backtest/league-edge-scan", params={
        "market_type": "moneyline", "player_query": "Jordan",
    })
    assert response.status_code == 422


def test_nhl_player_landing_normalizer_preserves_player_and_stat_paths():
    payload = {
        "playerId": 8478402,
        "firstName": {"default": "Connor"},
        "lastName": {"default": "McDavid"},
        "currentTeamAbbrev": "EDM",
        "position": "C",
        "featuredStats": {
            "regularSeason": {
                "subSeason": {"gamesPlayed": 70, "goals": 31, "assists": 65, "points": 96},
                "career": {"gamesPlayed": 700, "goals": 350},
            }
        },
        "height": "6'1",
        "weight": 194,
    }
    rows = data_sources.normalize_nhl_player_landing(
        payload, 8478402, observed_at="2026-12-19T12:00:00+00:00"
    )
    by_metric = {row["metric"]: row for row in rows}
    assert by_metric["featuredstats_regularseason_subseason_points"]["value_number"] == 96
    assert by_metric["featuredstats_regularseason_career_goals"]["value_number"] == 350
    assert by_metric["featuredstats_regularseason_subseason_points"]["entity_name"] == "Connor McDavid"
    assert by_metric["featuredstats_regularseason_subseason_points"]["context"]["team"] == "EDM"
    assert all("height" not in row["metric"] for row in rows)


def test_nhl_player_refresh_stores_normalized_player_stats(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    payload = {
        "playerId": 8478402,
        "firstName": {"default": "Connor"},
        "lastName": {"default": "McDavid"},
        "currentTeamAbbrev": "EDM",
        "featuredStats": {"regularSeason": {"subSeason": {"goals": 31, "points": 96}}},
    }
    monkeypatch.setattr(
        main_module, "nhl_data",
        lambda resource, date_value=None, game_id=None, team=None, player_id=None: {
            "provider": "nhl_web_api", "resource": resource, "data": payload,
            "checked_at": "2026-12-19T12:00:00+00:00", "source_url": "https://example.test",
        },
    )
    response = client.post(
        "/api/data/pro/nhl/player/refresh?player_id=8478402",
        headers={"X-Import-Key": "test-secret"},
    )
    assert response.status_code == 200
    assert response.json()["observations_inserted"] == 2
    saved = client.get(
        "/api/data/players", params={"q": "McDavid", "sport": "nhl"}
    )
    assert saved.status_code == 200
    assert saved.json()["players_found"] == 1
    assert saved.json()["players"][0]["player_name"] == "Connor McDavid"


def test_nhl_roster_normalizer_discovers_players_and_positions():
    payload = {
        "forwards": [
            {"id": 8478402, "firstName": {"default": "Connor"}, "lastName": {"default": "McDavid"}, "positionCode": "C"},
        ],
        "defensemen": [
            {"id": 8477934, "firstName": {"default": "Evan"}, "lastName": {"default": "Bouchard"}, "positionCode": "D"},
        ],
        "goalies": [
            {"id": 8479971, "firstName": {"default": "Stuart"}, "lastName": {"default": "Skinner"}, "positionCode": "G"},
        ],
    }
    rows = data_sources.normalize_nhl_roster(
        payload, "edm", observed_at="2026-12-19T12:00:00+00:00"
    )
    players = {row["entity_id"]: row for row in rows if row["metric"] == "position"}
    assert set(players) == {"8478402", "8477934", "8479971"}
    assert players["8478402"]["entity_name"] == "Connor McDavid"
    assert players["8478402"]["value_text"] == "C"
    assert players["8478402"]["context"]["team"] == "EDM"


def test_nhl_roster_refresh_persists_searchable_roster_members(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    payload = {
        "forwards": [
            {"id": 8478402, "firstName": {"default": "Connor"}, "lastName": {"default": "McDavid"}, "positionCode": "C"},
        ],
        "defensemen": [], "goalies": [],
    }
    monkeypatch.setattr(
        main_module, "nhl_data",
        lambda resource, date_value=None, game_id=None, team=None, player_id=None: {
            "provider": "nhl_web_api", "resource": resource, "data": payload,
            "checked_at": "2026-12-19T12:00:00+00:00", "source_url": "https://example.test",
        },
    )
    response = client.post(
        "/api/data/pro/nhl/roster/refresh?team=EDM",
        headers={"X-Import-Key": "test-secret"},
    )
    assert response.status_code == 200
    assert response.json()["observations_inserted"] == 3
    search = client.get("/api/data/players", params={"q": "McDavid", "sport": "nhl"})
    assert search.status_code == 200
    assert search.json()["players_found"] == 1
    player = search.json()["players"][0]
    assert player["player_name"] == "Connor McDavid"
    assert {metric["metric"] for metric in player["metrics"]} == {"roster_status", "position", "team"}


def test_espn_soccer_catalog_includes_more_international_and_lower_divisions():
    expected = {
        "ned.3", "sco.3", "sco.4", "bel.1", "tur.1", "gre.1",
        "jpn.1", "ksa.1", "aus.1", "eng.w.1", "caf.champions",
    }
    assert expected.issubset(set(data_sources.ESPN_SOCCER_LEAGUES))
    assert data_sources.ESPN_SOCCER_LEAGUES["sco.4"] == "Scotland League Two"


def test_espn_spread_normalizer_uses_favorite_flags_when_details_use_abbreviations():
    payload = {"items": [{
        "provider": {"name": "Example Book"},
        "details": "CHI", "spread": 4.5,
        "homeTeamOdds": {"spreadOdds": -110, "favorite": False},
        "awayTeamOdds": {"spreadOdds": -110, "favorite": True},
    }]}
    rows = data_sources.normalize_espn_odds(
        payload, "nfl", "401123999", home_team="Green Bay Packers",
        away_team="Chicago Bears",
    )
    spreads = {row["selection"]: row["line_value"] for row in rows if row["market_type"] == "spread"}
    assert spreads == {"Green Bay Packers": 4.5, "Chicago Bears": -4.5}


def test_espn_spread_normalizer_does_not_guess_favorite_when_team_cannot_be_matched():
    payload = {"items": [{
        "provider": {"name": "Example Book"},
        "details": "CHI -4.5", "spread": 4.5,
        "homeTeamOdds": {"spreadOdds": -110},
        "awayTeamOdds": {"spreadOdds": -110},
    }]}
    rows = data_sources.normalize_espn_odds(
        payload, "nfl", "401123998", home_team="Green Bay Packers",
        away_team="New York Jets",
    )
    assert not [row for row in rows if row["market_type"] == "spread"]


def test_espn_spread_normalizer_uses_line_from_details_when_numeric_spread_missing():
    payload = {"items": [{
        "provider": {"name": "Example Book"},
        "details": "Away FC -2.5",
        "homeTeamOdds": {"spreadOdds": -110},
        "awayTeamOdds": {"spreadOdds": -110},
    }]}
    rows = data_sources.normalize_espn_odds(
        payload, "soccer", "777", home_team="Home FC", away_team="Away FC",
        league_code="eng.1",
    )
    spreads = {row["selection"]: row["line_value"] for row in rows if row["market_type"] == "spread"}
    assert spreads == {"Home FC": 2.5, "Away FC": -2.5}


def test_espn_soccer_odds_normalizer_extracts_three_way_draw_price():
    payload = {"items": [{
        "provider": {"name": "Example Book"},
        "homeTeamOdds": {"moneyLine": 125},
        "awayTeamOdds": {"moneyLine": 210},
        "drawOdds": {"moneyLine": 240},
    }]}
    rows = data_sources.normalize_espn_odds(
        payload, "soccer", "401777", "Home FC", "Away FC",
        league_code="eng.1",
    )
    moneyline = {row["selection"]: row["odds_american"] for row in rows if row["market_type"] == "moneyline"}
    assert moneyline == {"Home FC": 125, "Away FC": 210, "Draw": 240}


@pytest.mark.parametrize(
    ("home_score", "away_score", "expected"),
    [(1, 1, "win"), (2, 1, "loss")],
)
def test_settle_market_history_treats_soccer_draw_as_third_outcome(monkeypatch, home_score, away_score, expected):
    from app.models import DataObservation, HistoricalMarketOutcome, MarketOddsSnapshot
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    start = datetime.now(timezone.utc) - timedelta(days=1)
    event_key = "espn:soccer:eng.1:draw-test"
    db = TestingSessionLocal()
    db.add_all([
        MarketOddsSnapshot(
            event_key=event_key, sport="soccer", league="eng.1", event_start_at=start,
            market_type="moneyline", market_name="Moneyline", selection="Draw",
            line_value=None, odds_american=240, bookmaker="TestBook",
            source="test", source_record_id="soccer-draw-price", snapshot_type="update",
            observed_at=start - timedelta(hours=2),
        ),
        DataObservation(
            sport="soccer", league="eng.1", event_key=event_key, event_start_at=start,
            entity_type="event", entity_id="draw-test", entity_name="Home FC vs Away FC",
            metric="game_status", value_text="Final", source="test",
            source_record_id="soccer-draw-status", observed_at=start + timedelta(hours=3), context={},
        ),
        DataObservation(
            sport="soccer", league="eng.1", event_key=event_key, event_start_at=start,
            entity_type="team", entity_id="HOME", entity_name="Home FC",
            metric="home_score", value_number=home_score, source="test",
            source_record_id="soccer-draw-home", observed_at=start + timedelta(hours=3), context={},
        ),
        DataObservation(
            sport="soccer", league="eng.1", event_key=event_key, event_start_at=start,
            entity_type="team", entity_id="AWAY", entity_name="Away FC",
            metric="away_score", value_number=away_score, source="test",
            source_record_id="soccer-draw-away", observed_at=start + timedelta(hours=3), context={},
        ),
    ])
    db.commit()
    db.close()
    response = client.post(
        "/api/data/settle-market-history",
        headers={"X-Import-Key": "edgewise-test-key"},
    )
    assert response.status_code == 200
    db = TestingSessionLocal()
    outcome = db.query(HistoricalMarketOutcome).filter_by(event_key=event_key).one()
    assert outcome.result == expected
    db.close()


def test_settle_market_history_soccer_draw_loses_home_and_away_three_way_prices(monkeypatch):
    from app.models import DataObservation, HistoricalMarketOutcome, MarketOddsSnapshot
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    start = datetime.now(timezone.utc) - timedelta(days=1)
    event_key = "espn:soccer:eng.1:three-way-tie"
    db = TestingSessionLocal()
    common = {
        "event_key": event_key, "sport": "soccer", "league": "eng.1",
        "event_start_at": start, "market_type": "moneyline", "market_name": "Moneyline",
        "line_value": None, "bookmaker": "TestBook", "source": "test",
        "snapshot_type": "update",
    }
    db.add_all([
        MarketOddsSnapshot(**common, selection="Home FC", odds_american=125,
                           source_record_id="three-way-home", observed_at=start - timedelta(hours=2)),
        MarketOddsSnapshot(**common, selection="Away FC", odds_american=210,
                           source_record_id="three-way-away", observed_at=start - timedelta(hours=2)),
        DataObservation(
            sport="soccer", league="eng.1", event_key=event_key, event_start_at=start,
            entity_type="event", entity_id="three-way-tie", entity_name="Home FC vs Away FC",
            metric="game_status", value_text="Final", source="test",
            source_record_id="three-way-status", observed_at=start + timedelta(hours=3), context={},
        ),
        DataObservation(
            sport="soccer", league="eng.1", event_key=event_key, event_start_at=start,
            entity_type="team", entity_id="HOME", entity_name="Home FC",
            metric="home_score", value_number=1, source="test",
            source_record_id="three-way-home-score", observed_at=start + timedelta(hours=3), context={},
        ),
        DataObservation(
            sport="soccer", league="eng.1", event_key=event_key, event_start_at=start,
            entity_type="team", entity_id="AWAY", entity_name="Away FC",
            metric="away_score", value_number=1, source="test",
            source_record_id="three-way-away-score", observed_at=start + timedelta(hours=3), context={},
        ),
    ])
    db.commit()
    db.close()
    response = client.post(
        "/api/data/settle-market-history",
        headers={"X-Import-Key": "edgewise-test-key"},
    )
    assert response.status_code == 200
    db = TestingSessionLocal()
    results = {
        row.selection: row.result
        for row in db.query(HistoricalMarketOutcome).filter_by(event_key=event_key).all()
    }
    assert results == {"Home FC": "loss", "Away FC": "loss"}
    db.close()


def test_settle_market_history_settles_player_props_only_from_game_scoped_player_stats(monkeypatch):
    from app.models import DataObservation, HistoricalMarketOutcome, MarketOddsSnapshot
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    start = datetime.now(timezone.utc) - timedelta(days=2)
    event_key = "test:nba:player-prop-settle"
    db = TestingSessionLocal()
    db.add_all([
        MarketOddsSnapshot(
            event_key=event_key, sport="basketball", league="NBA", event_start_at=start,
            market_type="player_prop", market_name="Player Points", selection="Jayson Tatum Over 24.5 points",
            line_value=24.5, odds_american=-110, bookmaker="TestBook", source="test",
            source_record_id="player-prop-price", snapshot_type="update", observed_at=start - timedelta(hours=1),
        ),
        DataObservation(
            sport="basketball", league="NBA", event_key=event_key, event_start_at=start,
            entity_type="event", entity_id="game-1", entity_name="Boston vs New York",
            metric="game_status", value_text="Final", source="test", source_record_id="player-prop-status",
            observed_at=start + timedelta(hours=4), context={},
        ),
        DataObservation(
            sport="basketball", league="NBA", event_key=event_key, event_start_at=start,
            entity_type="player", entity_id="player-0", entity_name="Jayson Tatum",
            metric="points_per_game", value_number=26.1, source="test", source_record_id="season-average",
            observed_at=start + timedelta(hours=4), context={"stat_scope": "season"},
        ),
        DataObservation(
            sport="basketball", league="NBA", event_key=event_key, event_start_at=start,
            entity_type="player", entity_id="player-0", entity_name="Jayson Tatum",
            metric="points", value_number=30, source="test", source_record_id="game-points",
            observed_at=start + timedelta(hours=4), context={"stat_scope": "game"},
        ),
    ])
    db.commit()
    db.close()
    response = client.post("/api/data/settle-market-history", headers={"X-Import-Key": "edgewise-test-key"})
    assert response.status_code == 200
    assert response.json()["outcomes_created"] == 1
    db = TestingSessionLocal()
    outcome = db.query(HistoricalMarketOutcome).filter(HistoricalMarketOutcome.market_type == "player_prop").one()
    assert outcome.result == "win"
    assert outcome.selection == "Jayson Tatum Over 24.5 points"
    db.close()


def test_settle_market_history_does_not_use_season_average_for_player_props(monkeypatch):
    from app.models import DataObservation, HistoricalMarketOutcome, MarketOddsSnapshot
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    start = datetime.now(timezone.utc) - timedelta(days=2)
    event_key = "test:nba:season-average-must-not-settle"
    db = TestingSessionLocal()
    db.add_all([
        MarketOddsSnapshot(
            event_key=event_key, sport="basketball", league="NBA", event_start_at=start,
            market_type="player_prop", market_name="Player Points", selection="Jayson Tatum Under 24.5 points",
            line_value=24.5, odds_american=-110, bookmaker="TestBook", source="test",
            source_record_id="season-prop-price", snapshot_type="update", observed_at=start - timedelta(hours=1),
        ),
        DataObservation(
            sport="basketball", league="NBA", event_key=event_key, event_start_at=start,
            entity_type="event", entity_id="game-2", entity_name="Boston vs New York",
            metric="game_status", value_text="Final", source="test", source_record_id="season-prop-status",
            observed_at=start + timedelta(hours=4), context={},
        ),
        DataObservation(
            sport="basketball", league="NBA", event_key=event_key, event_start_at=start,
            entity_type="player", entity_id="player-0", entity_name="Jayson Tatum",
            metric="points_per_game", value_number=22, source="test", source_record_id="season-only",
            observed_at=start + timedelta(hours=4), context={"stat_scope": "season"},
        ),
    ])
    db.commit()
    db.close()
    response = client.post("/api/data/settle-market-history", headers={"X-Import-Key": "edgewise-test-key"})
    assert response.status_code == 200
    assert response.json()["outcomes_created"] == 0
    assert response.json()["player_props_skipped_missing_or_ambiguous_stat"] == 1
    db = TestingSessionLocal()
    assert db.query(HistoricalMarketOutcome).filter(HistoricalMarketOutcome.market_type == "player_prop").count() == 0
    db.close()



def test_player_prop_settlement_supports_player_in_market_name_and_rejects_combo_props(monkeypatch):
    from app.models import DataObservation, HistoricalMarketOutcome, MarketOddsSnapshot
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    start = datetime.now(timezone.utc) - timedelta(days=2)
    event_key = "test:nba:market-name-player-and-combo-guard"
    db = TestingSessionLocal()
    common = {
        "event_key": event_key, "sport": "basketball", "league": "NBA",
        "event_start_at": start, "market_type": "player_prop", "line_value": 24.5,
        "odds_american": -110, "bookmaker": "TestBook", "source": "test",
        "snapshot_type": "update", "observed_at": start - timedelta(hours=1),
    }
    db.add_all([
        MarketOddsSnapshot(**common, market_name="Jayson Tatum Points", selection="Over", source_record_id="market-name-player"),
        MarketOddsSnapshot(**common, market_name="Jayson Tatum Points + Rebounds", selection="Over", source_record_id="combo-prop"),
        DataObservation(
            sport="basketball", league="NBA", event_key=event_key, event_start_at=start,
            entity_type="event", entity_id="game-3", entity_name="Boston vs New York",
            metric="game_status", value_text="Final", source="test", source_record_id="market-name-status",
            observed_at=start + timedelta(hours=4), context={},
        ),
        DataObservation(
            sport="basketball", league="NBA", event_key=event_key, event_start_at=start,
            entity_type="player", entity_id="player-0", entity_name="Jayson Tatum",
            metric="points", value_number=30, source="test", source_record_id="market-name-points",
            observed_at=start + timedelta(hours=4), context={"stat_scope": "game"},
        ),
    ])
    db.commit()
    db.close()
    response = client.post("/api/data/settle-market-history", headers={"X-Import-Key": "edgewise-test-key"})
    assert response.status_code == 200
    assert response.json()["outcomes_created"] == 1
    assert response.json()["player_props_skipped_unknown_market"] == 1
    db = TestingSessionLocal()
    outcomes = db.query(HistoricalMarketOutcome).filter(HistoricalMarketOutcome.market_type == "player_prop").all()
    assert len(outcomes) == 1
    assert outcomes[0].market_name == "Jayson Tatum Points"
    assert outcomes[0].result == "win"
    db.close()


def test_mlb_game_log_player_stats_are_linked_to_the_game_and_scoped_as_single_game():
    payload = {
        "stats": [{
            "splits": [{
                "season": "2026",
                "date": "2026-06-15",
                "game": {"gamePk": 987654},
                "player": {"fullName": "Pitcher Example"},
                "stat": {"strikeOuts": 8, "inningsPitched": "6.0", "gamesPlayed": 1},
            }]
        }]
    }
    rows = data_sources.normalize_mlb_player_stats(
        payload, person_id=123, season=2026, group="pitching", split_type="gameLog",
        observed_at="2026-06-16T12:00:00+00:00",
    )
    strikeouts = next(row for row in rows if row["metric"] == "strikeouts")
    assert strikeouts["event_key"] == "mlb:987654"
    assert strikeouts["entity_id"] == "123"
    assert strikeouts["context"]["stat_scope"] == "game"
    assert strikeouts["context"]["game_pk"] == "987654"
    assert strikeouts["context"]["game_date"] == "2026-06-15"
    assert strikeouts["value_number"] == 8.0


def test_mlb_season_player_stats_are_not_mislabeled_as_game_stats():
    payload = {"stats": [{"splits": [{"season": "2026", "stat": {"strikeOuts": 180}}]}]}
    rows = data_sources.normalize_mlb_player_stats(
        payload, person_id=123, season=2026, group="pitching", split_type="season",
        observed_at="2026-10-01T12:00:00+00:00",
    )
    assert rows[0]["event_key"] == ""
    assert rows[0]["context"]["stat_scope"] == "season"


def test_player_prop_settlement_supports_common_nfl_and_mlb_markets(monkeypatch):
    from app.models import DataObservation, HistoricalMarketOutcome, MarketOddsSnapshot
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "edgewise-test-key")
    start = datetime.now(timezone.utc) - timedelta(days=2)
    db = TestingSessionLocal()
    rows = []
    cases = [
        ("test:nfl:receiving-yards", "football", "NFL", "Justin Jefferson Receiving Yards", "Justin Jefferson", "receiving_yards", 95.5, 110.0),
        ("mlb:987654", "baseball", "MLB", "Shohei Ohtani Home Runs", "Shohei Ohtani", "home_runs", 1.0, 2.0),
    ]
    for index, (event_key, sport, league, market_name, player, metric, line, actual) in enumerate(cases):
        rows.extend([
            MarketOddsSnapshot(
                event_key=event_key, sport=sport, league=league, event_start_at=start,
                market_type="player_prop", market_name=market_name, selection="Over",
                line_value=line, odds_american=-110, bookmaker="TestBook", source="test",
                source_record_id=f"nfl-mlb-prop-quote-{index}", snapshot_type="update",
                observed_at=start - timedelta(hours=1),
            ),
            DataObservation(
                sport=sport, league=league, event_key=event_key, event_start_at=start,
                entity_type="event", entity_id=f"game-{index}", entity_name="Test game",
                metric="game_status", value_text="Final", source="test",
                source_record_id=f"nfl-mlb-prop-status-{index}",
                observed_at=start + timedelta(hours=4), context={},
            ),
            DataObservation(
                sport=sport, league=league, event_key=event_key, event_start_at=start,
                entity_type="player", entity_id=f"player-{index}", entity_name=player,
                metric=metric, value_number=actual, source="test",
                source_record_id=f"nfl-mlb-prop-stat-{index}",
                observed_at=start + timedelta(hours=4), context={"stat_scope": "game"},
            ),
        ])
    db.add_all(rows)
    db.commit()
    db.close()

    response = client.post(
        "/api/data/settle-market-history",
        headers={"X-Import-Key": "edgewise-test-key"},
    )
    assert response.status_code == 200
    assert response.json()["player_props_settled_from_game_stats"] == 2
    db = TestingSessionLocal()
    outcomes = db.query(HistoricalMarketOutcome).filter(
        HistoricalMarketOutcome.market_type == "player_prop"
    ).all()
    assert len(outcomes) == 2
    assert all(outcome.result == "win" for outcome in outcomes)
    db.close()


def test_nfl_game_player_stats_use_scoreboard_event_key_and_game_scope():
    rows = data_sources.normalize_nfl_rows("player_stats", [{
        "gsis_id": "00-0036322", "player_display_name": "Justin Jefferson",
        "recent_team": "MIN", "position": "WR", "season": "2026",
        "week": "16", "game_id": "2026_16_MIN_GB",
        "receiving_yards": "112", "receptions": "8",
    }], observed_at="2026-12-20T04:00:00+00:00")
    receiving_yards = next(row for row in rows if row["metric"] == "receiving_yards")
    assert receiving_yards["event_key"] == "nfl:2026_16_MIN_GB"
    assert receiving_yards["context"]["stat_scope"] == "game"
    assert receiving_yards["context"]["game_id"] == "2026_16_MIN_GB"
    assert receiving_yards["source_record_id"].startswith("00-0036322:nfl:2026_16_MIN_GB:")


def test_nfl_player_stats_without_game_id_are_not_marked_game_scoped():
    rows = data_sources.normalize_nfl_rows("player_stats", [{
        "gsis_id": "00-0036322", "player_display_name": "Justin Jefferson",
        "season": "2026", "week": "16", "receiving_yards": "112",
    }], observed_at="2026-12-20T04:00:00+00:00")
    assert rows[0]["event_key"] == ""
    assert rows[0]["context"]["stat_scope"] == "unknown"


def test_nhl_boxscore_normalizer_emits_game_scoped_skater_and_goalie_stats():
    payload = {
        "startTimeUTC": "2026-12-19T23:00:00Z",
        "playerByGameStats": {
            "awayTeam": {
                "forwards": [{
                    "playerId": 8478402, "name": {"default": "Connor McDavid"},
                    "goals": 1, "assists": 2, "points": 3, "shots": 5,
                }],
                "defense": [],
                "goalies": [{
                    "playerId": 8479971, "name": {"default": "Stuart Skinner"},
                    "saves": 27, "shotsAgainst": 30, "goalsAgainst": 3,
                }],
            },
            "homeTeam": {"forwards": [], "defense": [], "goalies": []},
        },
    }
    rows = data_sources.normalize_nhl_boxscore(
        payload, 2026020999, observed_at="2026-12-20T02:00:00+00:00",
        game_context={
            "awayTeam": {"abbrev": "EDM", "name": {"default": "Edmonton"}},
            "homeTeam": {"abbrev": "CHI", "name": {"default": "Chicago"}},
        },
    )
    stats = {(row["entity_id"], row["metric"]): row for row in rows}
    assert stats[("8478402", "points")]["value_number"] == 3
    assert stats[("8478402", "shots")]["value_number"] == 5
    assert stats[("8479971", "saves")]["value_number"] == 27
    assert stats[("8478402", "points")]["event_key"] == "nhl:2026020999"
    assert stats[("8478402", "points")]["context"]["stat_scope"] == "game"
    assert stats[("8478402", "points")]["context"]["opponent_team"] == "Chicago"
    assert stats[("8478402", "points")]["context"]["home_away"] == "away"


def test_nhl_boxscore_refresh_persists_game_player_stats(monkeypatch):
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    payload = {
        "playerByGameStats": {
            "awayTeam": {"forwards": [{
                "playerId": 8478402, "name": {"default": "Connor McDavid"},
                "goals": 1, "points": 1, "shots": 4,
            }], "defense": [], "goalies": []},
            "homeTeam": {"forwards": [], "defense": [], "goalies": []},
        }
    }
    monkeypatch.setattr(
        main_module, "nhl_data",
        lambda resource, date_value=None, game_id=None, team=None, player_id=None: {
            "provider": "nhl_web_api", "resource": resource, "data": payload,
            "checked_at": "2026-12-20T02:00:00+00:00", "source_url": "https://example.test",
        },
    )
    response = client.post(
        "/api/data/pro/nhl/boxscore/refresh?game_id=2026020999",
        headers={"X-Import-Key": "test-secret"},
    )
    assert response.status_code == 200
    assert response.json()["observations_inserted"] == 3
    saved = client.get("/api/data/observations", params={
        "sport": "nhl", "event_key": "nhl:2026020999", "entity_type": "player",
    })
    assert saved.status_code == 200
    assert len(saved.json()) >= 3


def test_nhl_bulk_boxscore_refresh_only_fetches_live_or_final_games(monkeypatch):
    from app.models import DataObservation
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    calls = []
    scoreboard = {
        "games": [
            {"id": 2026020999, "gameState": "LIVE",
             "startTimeUTC": "2026-12-19T23:00:00Z",
             "awayTeam": {"abbrev": "EDM", "name": {"default": "Edmonton"}, "score": 2},
             "homeTeam": {"abbrev": "CHI", "name": {"default": "Chicago"}, "score": 1}},
            {"id": 2026021000, "gameState": "FUT",
             "startTimeUTC": "2026-12-20T01:00:00Z",
             "awayTeam": {"abbrev": "BOS", "name": {"default": "Boston"}},
             "homeTeam": {"abbrev": "NYR", "name": {"default": "New York Rangers"}}},
        ]
    }
    boxscore = {
        "playerByGameStats": {
            "awayTeam": {"forwards": [{
                "playerId": 8478402, "name": {"default": "Connor McDavid"},
                "goals": 1, "points": 2, "shots": 4,
            }], "defense": [], "goalies": []},
            "homeTeam": {"forwards": [], "defense": [], "goalies": []},
        }
    }

    def fake_nhl_data(resource, date_value=None, game_id=None, team=None, player_id=None):
        calls.append((resource, game_id))
        data = scoreboard if resource == "score" else boxscore
        return {
            "provider": "nhl_web_api", "resource": resource, "data": data,
            "checked_at": "2026-12-20T02:00:00+00:00",
            "source_url": f"https://example.test/{resource}",
        }

    monkeypatch.setattr(main_module, "nhl_data", fake_nhl_data)
    monkeypatch.setattr(main_module, "espn_league_scoreboard", lambda sport, league, date_value: {
        "provider": "espn_public_data", "source_url": "https://example.test/espn/nhl",
        "checked_at": "2026-12-20T02:00:00+00:00",
        "data": {"events": [{
            "id": "401999999",
            "competitions": [{"competitors": [
                {"homeAway": "away", "team": {"abbreviation": "EDM", "displayName": "Edmonton Oilers"}},
                {"homeAway": "home", "team": {"abbreviation": "CHI", "displayName": "Chicago Blackhawks"}},
            ]}],
        }]},
    })
    response = client.post(
        "/api/data/pro/nhl/boxscores/refresh?date=2026-12-19",
        headers={"X-Import-Key": "test-secret"},
    )
    assert response.status_code == 200
    assert calls == [("score", None), ("boxscore", 2026020999)]
    assert response.json()["observations_inserted"] >= 9
    db = TestingSessionLocal()
    aliased = db.query(DataObservation).filter(
        DataObservation.event_key == "espn:hockey:NHL:401999999",
        DataObservation.entity_id == "8478402",
        DataObservation.metric == "points",
    ).first()
    assert aliased is not None
    assert aliased.context["stat_scope"] == "game"
    assert aliased.context["home_away"] == "away"
    assert aliased.context["opponent_team"] == "Chicago"
    assert aliased.context["opponent_team_id"] == "CHI"
    assert aliased.context["home_away"] == "away"
    db.close()


def test_nfl_player_stats_refresh_crosswalks_game_ids_to_espn_odds_ids(monkeypatch):
    from app.models import DataObservation
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")

    def fake_nflverse(resource, season):
        if resource == "player_stats":
            rows = [{
                "gsis_id": "00-0036322", "player_display_name": "Justin Jefferson",
                "recent_team": "MIN", "position": "WR", "season": "2026",
                "week": "16", "game_id": "2026_16_MIN_GB",
                "receiving_yards": "112", "receptions": "8",
            }]
        else:
            rows = [{
                "game_id": "2026_16_MIN_GB", "gameday": "2026-12-19",
                "away_team": "MIN", "home_team": "GB",
            }]
        return {
            "provider": "nflverse", "source_url": "https://example.test/nfl",
            "checked_at": "2026-12-20T04:00:00+00:00", "data": rows,
        }

    monkeypatch.setattr(main_module, "nflverse_data", fake_nflverse)
    monkeypatch.setattr(main_module, "espn_league_scoreboard", lambda sport, league, date_value: {
        "provider": "espn_public_data", "source_url": "https://example.test/espn/nfl",
        "checked_at": "2026-12-20T04:00:00+00:00",
        "data": {"events": [{
            "id": "401777777",
            "competitions": [{"competitors": [
                {"homeAway": "away", "team": {"abbreviation": "MIN", "displayName": "Minnesota Vikings"}},
                {"homeAway": "home", "team": {"abbreviation": "GB", "displayName": "Green Bay Packers"}},
            ]}],
        }]},
    })
    response = client.post(
        "/api/data/pro/nfl/player_stats/refresh?season=2026",
        headers={"X-Import-Key": "test-secret"},
    )
    assert response.status_code == 200
    assert response.json()["observations_inserted"] == 4
    db = TestingSessionLocal()
    aliased = db.query(DataObservation).filter(
        DataObservation.event_key == "espn:football:NFL:401777777",
        DataObservation.entity_id == "00-0036322",
        DataObservation.metric == "receiving_yards",
    ).first()
    assert aliased is not None
    assert aliased.value_number == 112
    assert aliased.context["stat_scope"] == "game"
    assert aliased.context["opponent_team"] == "GB"
    assert aliased.context["opponent_team_id"] == "GB"
    assert aliased.context["home_away"] == "away"
    assert aliased.event_start_at is not None
    assert aliased.event_start_at.isoformat().startswith("2026-12-19")
    db.close()



def test_nfl_play_by_play_refresh_persists_red_zone_opportunities_with_game_context(monkeypatch):
    from app.models import DataObservation
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")

    def fake_nflverse(resource, season):
        if resource == "play_by_play":
            rows = [
                {"season": "2026", "week": "16", "game_id": "2026_16_MIN_GB",
                 "game_date": None, "posteam": "MIN", "defteam": "GB", "yardline_100": "18",
                 "goal_to_go": "0", "pass_attempt": "1", "receiver_player_id": "00-0036322",
                 "receiver_player_name": "Justin Jefferson"},
                {"season": "2026", "week": "16", "game_id": "2026_16_MIN_GB",
                 "posteam": "MIN", "defteam": "GB", "yardline_100": "4",
                 "goal_to_go": "1", "pass_attempt": "1", "receiver_player_id": "00-0036322",
                 "receiver_player_name": "Justin Jefferson"},
                {"season": "2026", "week": "16", "game_id": "2026_16_MIN_GB",
                 "posteam": "MIN", "defteam": "GB", "yardline_100": "2",
                 "goal_to_go": "1", "rush_attempt": "1", "rusher_player_id": "00-0034567",
                 "rusher_player_name": "Aaron Jones"},
            ]
        else:
            rows = [{
                "game_id": "2026_16_MIN_GB", "gameday": "2026-12-19",
                "away_team": "MIN", "home_team": "GB",
            }]
        return {
            "provider": "nflverse", "source_url": "https://example.test/nfl",
            "checked_at": "2026-12-20T04:00:00+00:00", "data": rows,
        }

    monkeypatch.setattr(main_module, "nflverse_data", fake_nflverse)
    monkeypatch.setattr(main_module, "espn_league_scoreboard", lambda sport, league, date_value: {
        "provider": "espn_public_data", "source_url": "https://example.test/espn/nfl",
        "checked_at": "2026-12-20T04:00:00+00:00",
        "data": {"events": [{
            "id": "401777777",
            "competitions": [{"competitors": [
                {"homeAway": "away", "team": {"abbreviation": "MIN", "displayName": "Minnesota Vikings"}},
                {"homeAway": "home", "team": {"abbreviation": "GB", "displayName": "Green Bay Packers"}},
            ]}],
        }]},
    })
    url = "/api/data/pro/nfl/play_by_play/refresh?season=2026"
    headers = {"X-Import-Key": "test-secret"}
    response = client.post(url, headers=headers)
    assert response.status_code == 200
    assert response.json()["observations_inserted"] == 26

    db = TestingSessionLocal()
    target = db.query(DataObservation).filter(
        DataObservation.event_key == "espn:football:NFL:401777777",
        DataObservation.entity_id == "00-0036322",
        DataObservation.metric == "red_zone_targets",
    ).first()
    inside_five = db.query(DataObservation).filter(
        DataObservation.event_key == "espn:football:NFL:401777777",
        DataObservation.entity_id == "00-0036322",
        DataObservation.metric == "inside_5_targets",
    ).first()
    goal_line_carry = db.query(DataObservation).filter(
        DataObservation.event_key == "espn:football:NFL:401777777",
        DataObservation.entity_id == "00-0034567",
        DataObservation.metric == "goal_to_go_carries",
    ).first()
    assert target is not None and target.value_number == 2
    assert inside_five is not None and inside_five.value_number == 1
    assert goal_line_carry is not None and goal_line_carry.value_number == 1
    assert target.context["opponent_team_id"] == "GB"
    assert target.context["home_away"] == "away"
    assert target.context["stat_scope"] == "game"
    assert target.event_start_at is not None
    db.close()

    repeated = client.post(url, headers=headers)
    assert repeated.status_code == 200
    assert repeated.json()["observations_inserted"] == 0
    assert repeated.json()["observations_already_present"] == 26


def test_mlb_game_log_refresh_crosswalks_game_pks_to_espn_odds_ids(monkeypatch):
    from app.models import DataObservation
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    game_row = sample_observation(
        sport="baseball", league="MLB", entity_type="player", entity_id="660271",
        metric="home_runs", value_number=2, value_text=None, source="mlb_stats_api",
        source_record_id="660271:mlb:778899:hitting:gameLog:home_runs",
        observed_at="2026-07-10T23:00:00+00:00",
        context={"season": "2026", "split": "gameLog", "stat_scope": "game",
                 "game_pk": "778899", "game_date": "2026-07-10"},
    )
    game_row["event_key"] = "mlb:778899"
    monkeypatch.setattr(main_module, "mlb_player_stats", lambda *args: {
        "checked_at": "2026-07-10T23:05:00+00:00",
        "normalized_observations": [game_row],
    })
    monkeypatch.setattr(main_module, "mlb_scoreboard", lambda day: {
        "data": {"dates": [{"games": [{
            "gamePk": 778899,
            "teams": {
                "away": {"team": {"name": "Chicago Cubs"}},
                "home": {"team": {"name": "Milwaukee Brewers"}},
            },
        }]}]},
    })
    monkeypatch.setattr(main_module, "espn_scoreboard", lambda sport, day: {
        "data": {"events": [{
            "id": "401888888",
            "competitions": [{"competitors": [
                {"team": {"displayName": "Chicago Cubs"}},
                {"team": {"displayName": "Milwaukee Brewers"}},
            ]}],
        }]},
    })
    response = client.post(
        "/api/data/mlb/player/660271/stats/refresh",
        params={"season": 2026, "group": "hitting", "stats": "gameLog"},
        headers={"X-Import-Key": "test-secret"},
    )
    assert response.status_code == 200
    db = TestingSessionLocal()
    aliased = db.query(DataObservation).filter(
        DataObservation.event_key == "espn:baseball:MLB:401888888",
        DataObservation.entity_id == "660271",
        DataObservation.metric == "home_runs",
    ).first()
    assert aliased is not None
    assert aliased.value_number == 2
    assert aliased.context["stat_scope"] == "game"
    assert aliased.context["event_key_alias_of"] == "mlb:778899"
    db.close()


def test_espn_ncaab_boxscore_normalizer_creates_game_scoped_player_observations():
    payload = {
        "header": {"competitions": [{
            "date": "2026-12-18T23:00:00Z",
            "competitors": [
                {"id": "150", "homeAway": "home", "team": {"id": "150", "displayName": "Example State"}},
                {"id": "151", "homeAway": "away", "team": {"id": "151", "displayName": "Rival College"}},
            ],
        }]},
        "boxscore": {"players": [{
            "team": {"id": "150", "displayName": "Example State"},
            "statistics": [{
                "name": "traditional", "keys": ["MIN", "FG", "3PT", "FT", "REB", "AST", "PTS"],
                "labels": ["MIN", "FG", "3PT", "FT", "REB", "AST", "PTS"],
                "athletes": [{
                    "athlete": {"id": "9001", "displayName": "Jordan Example"},
                    "stats": ["32:15", "8-14", "3-6", "4-4", "7", "5", "23"],
                }],
            }],
        }]},
    }
    rows = data_sources.normalize_espn_ncaab_boxscore(
        payload, "401777001", "2026-12-19T01:00:00+00:00"
    )
    stats = {row["metric"]: row for row in rows}
    assert stats["pts"]["value_number"] == 23
    assert stats["reb"]["value_number"] == 7
    assert stats["ast"]["value_number"] == 5
    assert stats["min"]["value_number"] == pytest.approx(32.25)
    assert stats["fg_made"]["value_number"] == 8
    assert stats["fg_attempts"]["value_number"] == 14
    assert stats["3pt_made"]["value_number"] == 3
    assert stats["3pt_attempts"]["value_number"] == 6
    assert stats["ft_made"]["value_number"] == 4
    assert stats["ft_attempts"]["value_number"] == 4
    assert all(row["context"]["stat_scope"] == "game" for row in rows)
    assert all(row["event_key"] == "espn:ncaab:mens-college-basketball:401777001" for row in rows)
    assert all(row["entity_id"] == "9001" for row in rows)
    assert all(row["context"]["opponent_team_id"] == "151" for row in rows)
    assert all(row["context"]["opponent_team"] == "Rival College" for row in rows)
    assert all(row["context"]["home_away"] == "home" for row in rows)


def test_ncaab_boxscore_refresh_fetches_only_live_or_final_events_and_persists_players(monkeypatch):
    from app.models import DataObservation
    monkeypatch.setenv("HISTORICAL_IMPORT_KEY", "test-secret")
    events = {"events": [
        {"id": "401777001", "competitions": [{"status": {"type": {"name": "STATUS_FINAL", "completed": True}}}]},
        {"id": "401777002", "competitions": [{"status": {"type": {"name": "STATUS_SCHEDULED", "completed": False}}}]},
    ]}
    summary = {"header": {"competitions": [{"date": "2026-12-18T23:00:00Z"}]},
               "boxscore": {"players": [{
                   "team": {"id": "150", "displayName": "Example State"},
                   "statistics": [{"keys": ["PTS", "REB"], "labels": ["PTS", "REB"],
                       "athletes": [{"athlete": {"id": "9001", "displayName": "Jordan Example"},
                                     "stats": ["23", "7"]}]}],
               }]}}
    calls = []
    monkeypatch.setattr(main_module, "espn_league_scoreboard", lambda *args: {
        "provider": "espn_public_data", "checked_at": "2026-12-19T01:00:00+00:00",
        "source_url": "https://example.test/scoreboard", "data": events,
    })
    def fake_summary(event_id):
        calls.append(event_id)
        return {"provider": "espn_public_data", "checked_at": "2026-12-19T01:05:00+00:00",
                "source_url": f"https://example.test/{event_id}", "data": summary}
    monkeypatch.setattr(main_module, "espn_ncaab_event_summary", fake_summary)
    response = client.post(
        "/api/data/pro/ncaab/boxscores/refresh?date=2026-12-18",
        headers={"X-Import-Key": "test-secret"},
    )
    assert response.status_code == 200
    assert calls == ["401777001"]
    assert response.json()["observations_inserted"] == 2
    saved = client.get("/api/data/observations", params={
        "sport": "ncaab", "event_key": "espn:ncaab:mens-college-basketball:401777001",
        "entity_type": "player",
    })
    assert saved.status_code == 200
    assert len(saved.json()) == 2
    assert all(row["context"]["stat_scope"] == "game" for row in saved.json())



def test_player_prop_baseline_reports_recent_game_log_hit_rates_without_forecasting():
    from app.models import DataObservation
    base = datetime(2026, 12, 10, tzinfo=timezone.utc)
    values = [24, 18, 20, 30, 12]
    with TestingSessionLocal() as db:
        for index, value in enumerate(values):
            game_key = f"ncaab:prop-game-{index}"
            game_date = (base + timedelta(days=index)).date().isoformat()
            db.add(DataObservation(
                sport="ncaab", league="NCAA Men's Division I", entity_type="player",
                entity_id="prop-player-1", entity_name="Example Guard", metric="points",
                value_number=value, unit="points", source="test-feed",
                source_record_id=f"prop-game-{index}", event_key=game_key,
                # Deliberately reverse ingestion time: backfilled feeds must still
                # order the sample by the actual game date, not arrival time.
                observed_at=base + timedelta(days=4 - index),
                context={
                    "stat_scope": "game", "game_date": game_date,
                    "opponent_team_id": "team-a" if index % 2 == 0 else "team-b",
                    "opponent_team": "Team A" if index % 2 == 0 else "Team B",
                    "home_away": "home" if index % 2 == 0 else "away",
                },
            ))
            db.add(DataObservation(
                sport="ncaab", league="NCAA Men's Division I", entity_type="player",
                entity_id="prop-player-1", entity_name="Example Guard", metric="min",
                value_number=30 + index, unit="minutes", source="test-feed",
                source_record_id=f"prop-minutes-{index}", event_key=game_key,
                observed_at=base + timedelta(days=4 - index),
                context={"stat_scope": "game", "game_date": game_date},
            ))
        db.commit()
    response = client.get(
        "/api/data/players/prop-player-1/prop-baseline",
        params={"sport": "ncaab", "metric": "points", "line": 20},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["games_available"] == 5
    assert data["last_5"]["games"] == 5
    assert data["last_5"]["average"] == 20.8
    assert data["last_5"]["hit_rate_over"] == 40.0
    assert data["last_5"]["hit_rate_under"] == 40.0
    assert data["last_5"]["push_rate"] == 20.0
    assert data["consistency"]["sample_games"] == 5
    assert data["consistency"]["sample_standard_deviation"] is not None
    assert data["consistency"]["current_over_streak"] == 0
    assert data["games"][0]["value"] == 12
    assert data["recent_trend"] is None
    assert data["workload"]["metric"] == "min"
    assert data["workload"]["games_with_data"] == 5
    assert data["workload"]["last_5_average"] == 32.0
    assert len(data["opponent_splits"]) == 2
    assert data["opponent_splits"][0]["games"] == 3
    assert data["opponent_splits"][0]["opponent_team"] == "Team A"
    assert "not predictive probabilities" in data["data_note"]
    assert data["recency_weighted_baseline"] is None  # eight-game minimum is intentional


def test_nfl_team_stats_are_game_scoped_and_prop_baseline_shows_team_level_defense_allowed():
    from app.models import DataObservation

    normalized = data_sources.normalize_nfl_rows("team_stats", [{
        "season": "2026", "week": "1", "game_id": "2026_01_AAA_BBB",
        "team": "AAA", "opponent_team": "BBB", "passing_yards": "275",
    }], "2026-09-10T00:00:00+00:00")
    passing_row = next(row for row in normalized if row["metric"] == "passing_yards")
    assert passing_row["event_key"] == "nfl:2026_01_AAA_BBB"
    assert passing_row["context"]["stat_scope"] == "game"
    assert passing_row["context"]["opponent_team_id"] == "BBB"

    base = datetime(2026, 9, 10, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        # Deliberately make ingest order disagree with game order. "Last five"
        # must follow the actual NFL week encoded in the canonical event key.
        for index, yards in enumerate((100, 200, 300, 400, 500, 600)):
            week = index + 1
            event_key = f"nfl:2026_{week:02d}_OFF_BBB"
            observed_at = base + timedelta(days=5 - index)
            db.add(DataObservation(
                sport="nfl", league="NFL", entity_type="team", entity_id=f"OFF{index}",
                entity_name=f"Offense {index}", metric="passing_yards",
                value_number=yards, unit="yards", source="nflverse",
                source_record_id=f"team-game-{index}", event_key=event_key,
                observed_at=observed_at,
                context={
                    "stat_scope": "game", "game_id": event_key,
                    "team": f"OFF{index}", "opponent_team_id": "BBB",
                    "opponent_team": "BBB",
                },
            ))
            db.add(DataObservation(
                sport="nfl", league="NFL", entity_type="player", entity_id="nfl-player-1",
                entity_name="Example Receiver", metric="receiving_yards",
                value_number=70 + index, unit="yards", source="nflverse",
                source_record_id=f"player-game-{index}", event_key=event_key,
                observed_at=observed_at,
                context={
                    "stat_scope": "game", "game_date": (base + timedelta(days=index)).date().isoformat(),
                    "opponent_team_id": "BBB", "opponent_team": "BBB",
                    "position": "WR",
                },
            ))
        db.commit()

    response = client.get(
        "/api/data/players/nfl-player-1/prop-baseline",
        params={"sport": "nfl", "metric": "receiving_yards", "line": 65},
    )
    assert response.status_code == 200
    data = response.json()
    assert len(data["opponent_defense"]) == 1
    defense = data["opponent_defense"][0]
    assert defense["team_id"] == "BBB"
    assert defense["games_sampled"] == 6
    assert defense["offensive_production_allowed"]["passing_yards"]["average_allowed"] == 350
    assert defense["offensive_production_allowed"]["passing_yards"]["last_5_average"] == 400
    assert "Not position-specific" in defense["note"]


def test_nfl_prop_baseline_groups_opponent_player_production_by_position():
    from app.models import DataObservation

    base = datetime(2026, 10, 1, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        # Two wide receivers and one tight end against the same defense.
        rows = [
            ("wr-1", "WR", "receiving_yards", 80),
            ("wr-2", "WR", "receiving_yards", 45),
            ("te-1", "TE", "receiving_yards", 35),
            ("wr-1", "WR", "receptions", 6),
            ("wr-2", "WR", "receptions", 3),
            ("te-1", "TE", "receptions", 4),
        ]
        for index, (player_id, position, metric, value) in enumerate(rows):
            db.add(DataObservation(
                sport="nfl", league="NFL", entity_type="player",
                entity_id=player_id, entity_name=player_id,
                metric=metric, value_number=value, unit="",
                source="nflverse", source_record_id=f"pos-{index}",
                event_key="nfl:game-2026-05", observed_at=base + timedelta(seconds=index),
                event_start_at=base,
                context={
                    "stat_scope": "game", "game_date": "2026-10-01",
                    "opponent_team_id": "DEF", "opponent_team": "Defense",
                    "position": position,
                },
            ))
        # Season aggregates must never be mixed into per-game matchup totals.
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="wr-season-total", entity_name="WR Season Total",
            metric="receiving_yards", value_number=1800, unit="yards",
            source="nflverse", source_record_id="pos-season-total",
            event_key="nfl:season-2026", observed_at=base + timedelta(days=100),
            context={"stat_scope":"season", "opponent_team_id":"DEF",
                     "opponent_team":"Defense", "position":"WR"},
        ))
        # A second game proves averages use game totals, not player-row averages.
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="wr-3", entity_name="wr-3", metric="receiving_yards",
            value_number=100, unit="yards", source="nflverse",
            source_record_id="pos-second-game", event_key="nfl:game-2026-06",
            observed_at=base + timedelta(days=7),
            event_start_at=base + timedelta(days=1),
            context={"stat_scope":"game", "game_date":"2026-10-02",
                     "opponent_team_id":"DEF", "opponent_team":"Defense", "position":"WR"},
        ))
        # Four intervening games make the last-five window exclude the
        # oldest game; IDs intentionally do not follow game-date order.
        for offset, value in enumerate((10, 20, 30, 40), start=2):
            db.add(DataObservation(
                sport="nfl", league="NFL", entity_type="player",
                entity_id=f"wr-extra-{offset}", entity_name=f"WR Extra {offset}",
                metric="receiving_yards", value_number=value, unit="yards",
                source="nflverse", source_record_id=f"pos-extra-{offset}",
                event_key=f"nfl:opaque-{10-offset}",
                observed_at=base + timedelta(days=offset),
                event_start_at=base + timedelta(days=offset),
                context={"stat_scope":"game", "game_date":f"2026-10-{offset+1:02d}",
                         "opponent_team_id":"DEF", "opponent_team":"Defense", "position":"WR"},
            ))
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="target-player", entity_name="Target",
            metric="receiving_yards", value_number=50, unit="yards",
            source="nflverse", source_record_id="target-player-game",
            event_key="nfl:game-2026-05", observed_at=base,
            context={"stat_scope":"game", "opponent_team_id":"DEF",
                     "opponent_team":"Defense", "position":"FB"},
        ))
        db.commit()

    response = client.get(
        "/api/data/players/target-player/prop-baseline",
        params={"sport":"nfl", "metric":"receiving_yards", "line":45},
    )
    assert response.status_code == 200
    data = response.json()
    defense = next(item for item in data["opponent_position_defense"] if item["team_id"] == "DEF")
    wr = next(item for item in defense["positions"] if item["position"] == "WR")
    te = next(item for item in defense["positions"] if item["position"] == "TE")
    assert wr["production_allowed"]["receiving_yards"]["games"] == 6
    assert wr["production_allowed"]["receiving_yards"]["average_allowed"] == 54.17
    # Opaque event IDs sort the opposite way from actual kickoff dates here.
    # The oldest 100-yard game must fall outside the five-game window.
    assert wr["production_allowed"]["receiving_yards"]["last_5_average"] == 40
    assert wr["production_allowed"]["receptions"]["average_allowed"] == 9
    assert te["production_allowed"]["receiving_yards"]["average_allowed"] == 35
    assert "not adjusted" in defense["note"]


def test_nfl_fantasy_baseline_reports_opportunity_usage_separately():
    from app.models import DataObservation

    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        for week, (targets, receptions, carries, snap_pct) in enumerate([
            (10, 7, 2, 82.0), (8, 5, 3, 79.0), (6, 4, 4, 75.0),
            (4, 3, 5, 70.0), (2, 1, 6, 65.0), (5, 3, 4, 72.0),
        ], start=1):
            event = f"nfl:usage-{week}"
            for index, (metric, value) in enumerate({
                "receiving_yards": 50, "targets": targets, "receptions": receptions,
                "carries": carries, "snap_pct": snap_pct,
            }.items()):
                db.add(DataObservation(
                    sport="nfl", league="NFL", entity_type="player",
                    entity_id="usage-player", entity_name="Usage Player",
                    metric=metric, value_number=value, unit="",
                    source="nflverse", source_record_id=f"usage-{week}-{metric}",
                    event_key=event, observed_at=base + timedelta(days=week, seconds=index),
                    context={"stat_scope":"game", "game_date":f"2026-11-{week:02d}"},
                ))
        db.commit()

    response = client.get("/api/data/players/usage-player/fantasy-baseline")
    assert response.status_code == 200
    usage = response.json()["opportunity_usage"]
    assert usage["targets"]["games_with_data"] == 6
    assert usage["targets"]["last_5_average"] == pytest.approx(5.0)
    assert usage["targets"]["previous_5_average"] == pytest.approx(10.0)
    assert usage["targets"]["recent_change"] == pytest.approx(-5.0)
    assert usage["snap_pct"]["last_5_average"] == pytest.approx(72.2)

def test_nfl_fantasy_baseline_calculates_standard_half_ppr_and_full_ppr():
    from app.models import DataObservation

    base = datetime(2026, 10, 1, tzinfo=timezone.utc)
    stats = {
        "passing_yards": 250, "passing_tds": 2, "interceptions": 1,
        "rushing_yards": 20, "rushing_tds": 1, "receptions": 4,
        "receiving_yards": 30, "receiving_tds": 0, "fumbles_lost": 1,
    }
    with TestingSessionLocal() as db:
        for index, (metric, value) in enumerate(stats.items()):
            db.add(DataObservation(
                sport="nfl", league="NFL", entity_type="player",
                entity_id="fantasy-player", entity_name="Fantasy Player",
                metric=metric, value_number=value, unit="",
                source="nflverse", source_record_id=f"fantasy-{index}",
                event_key="nfl:fantasy-game-1", observed_at=base + timedelta(seconds=index),
                context={"stat_scope":"game", "game_date":"2026-10-01"},
            ))
        db.commit()

    standard = client.get("/api/data/players/fantasy-player/fantasy-baseline", params={"scoring":"standard"})
    half = client.get("/api/data/players/fantasy-player/fantasy-baseline", params={"scoring":"half_ppr"})
    ppr = client.get("/api/data/players/fantasy-player/fantasy-baseline", params={"scoring":"ppr"})
    assert standard.status_code == half.status_code == ppr.status_code == 200
    assert standard.json()["last_5"]["average"] == pytest.approx(25.0)
    assert half.json()["last_5"]["average"] == pytest.approx(27.0)
    assert ppr.json()["last_5"]["average"] == pytest.approx(29.0)
    assert ppr.json()["games_available"] == 1
    assert ppr.json()["game_logs"][0]["stat_metric_coverage_percent"] == 90.0
    assert ppr.json()["game_logs"][0]["stat_metrics_missing"] == ["two_point_conversions"]
    assert ppr.json()["average_stat_metric_coverage_percent"] == 90.0
    assert "treated as zero" in ppr.json()["data_note"]
    assert "not forward projections" in ppr.json()["data_note"]



def test_market_odds_persistence_retains_price_changes_without_duplicate_unchanged_quotes():
    from app.main import persist_market_odds
    from app.models import MarketOddsSnapshot

    base_time = datetime(2026, 12, 19, 10, tzinfo=timezone.utc)
    base = {
        "event_key": "test:nfl:movement", "sport": "nfl", "league": "NFL",
        "event_start_at": base_time + timedelta(days=1), "market_type": "moneyline",
        "market_name": "Moneyline", "selection": "GB", "line_value": None,
        "odds_american": -150, "bookmaker": "DraftKings", "source": "test",
        "source_record_id": "movement-gb-dk", "snapshot_type": "update",
        "observed_at": base_time,
    }
    with TestingSessionLocal() as db:
        assert persist_market_odds(db, [base]) == (1, 0)
        unchanged = {**base, "observed_at": base_time + timedelta(minutes=10)}
        assert persist_market_odds(db, [unchanged]) == (0, 1)
        moved = {**base, "odds_american": -135,
                 "observed_at": base_time + timedelta(minutes=20)}
        assert persist_market_odds(db, [moved]) == (1, 0)
        rows = db.query(MarketOddsSnapshot).filter(
            MarketOddsSnapshot.event_key == "test:nfl:movement"
        ).all()
        assert len(rows) == 2
    response = client.get("/api/odds/movement", params={"event_key": "test:nfl:movement"})
    assert response.status_code == 200
    movement = response.json()["movements"][0]
    assert movement["opening_odds_american"] == -150
    assert movement["current_odds_american"] == -135
    assert movement["snapshots"] == 2
    assert movement["price_changed"] is True


def test_market_odds_movement_keeps_opening_quote_when_feed_history_exceeds_old_query_cap():
    from app.models import MarketOddsSnapshot

    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    event_start = start + timedelta(days=30)
    rows = [
        MarketOddsSnapshot(
            event_key="test:nfl:long-history", sport="nfl", league="NFL",
            event_start_at=event_start, market_type="moneyline",
            market_name="Moneyline", selection="GB", line_value=None,
            odds_american=-150, bookmaker="TestBook", source="test",
            source_record_id="target-quote", snapshot_type="update",
            observed_at=start,
        ),
        MarketOddsSnapshot(
            event_key="test:nfl:long-history", sport="nfl", league="NFL",
            event_start_at=event_start, market_type="moneyline",
            market_name="Moneyline", selection="GB", line_value=None,
            odds_american=-135, bookmaker="TestBook", source="test",
            source_record_id="target-quote", snapshot_type="update",
            observed_at=start + timedelta(days=10),
        ),
    ]
    rows.extend(
        MarketOddsSnapshot(
            event_key=f"test:nfl:noise-{index}", sport="nfl", league="NFL",
            event_start_at=event_start, market_type="moneyline",
            market_name="Moneyline", selection="Home", line_value=None,
            odds_american=-110, bookmaker="TestBook", source="test",
            source_record_id=f"noise-{index}", snapshot_type="update",
            observed_at=start + timedelta(minutes=index + 1),
        )
        for index in range(5001)
    )
    with TestingSessionLocal() as db:
        db.add_all(rows)
        db.commit()

    response = client.get(
        "/api/odds/movement",
        params={"event_key": "test:nfl:long-history"},
    )
    assert response.status_code == 200
    movement = response.json()["movements"][0]
    assert movement["opening_odds_american"] == -150
    assert movement["current_odds_american"] == -135
    assert movement["snapshots"] == 2



def test_market_odds_movement_reports_line_changes_and_probability_shift():
    from app.main import persist_market_odds

    start = datetime(2026, 12, 19, 9, tzinfo=timezone.utc)
    base = {
        "event_key": "test:nfl:line-shift", "sport": "nfl", "league": "NFL",
        "event_start_at": start + timedelta(days=1), "market_type": "spread",
        "market_name": "Point Spread", "selection": "GB", "line_value": 3.5,
        "odds_american": -110, "bookmaker": "DraftKings", "source": "test",
        "source_record_id": "line-shift-gb-dk", "snapshot_type": "update",
        "observed_at": start,
    }
    with TestingSessionLocal() as db:
        assert persist_market_odds(db, [base]) == (1, 0)
        moved = {
            **base, "line_value": 4.5, "odds_american": -105,
            "observed_at": start + timedelta(minutes=15),
        }
        assert persist_market_odds(db, [moved]) == (1, 0)

    response = client.get("/api/odds/movement", params={"event_key": "test:nfl:line-shift"})
    assert response.status_code == 200
    movement = response.json()["movements"][0]
    assert movement["opening_line_value"] == 3.5
    assert movement["line_value"] == 4.5
    assert movement["line_changed"] is True
    assert movement["price_changed"] is True
    assert movement["opening_implied_probability_percent"] == pytest.approx(52.38, abs=0.01)
    assert movement["current_implied_probability_percent"] == pytest.approx(51.22, abs=0.01)


def test_league_edge_scan_ranking_uses_training_roi_not_holdout_roi():
    from app.models import HistoricalMarketOutcome

    start = datetime(2026, 2, 1, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        for segment, training_wins, holdout_wins in [
            ("TrainingLeader", 12, 0),
            ("HoldoutLeader", 8, 6),
        ]:
            for index in range(20):
                is_training = index < 14
                wins = training_wins if is_training else holdout_wins
                local_index = index if is_training else index - 14
                result = "win" if local_index < wins else "loss"
                db.add(HistoricalMarketOutcome(
                    event_key=f"scan-ranking-{segment}-{index}",
                    sport="nfl", league="NFL", event_start_at=start + timedelta(days=index),
                    market_type="moneyline", market_name="Moneyline",
                    selection=segment, line_value=None, odds_american=-110,
                    result=result, bookmaker="TestBook", is_closing_line=True,
                ))
        db.commit()

    response = client.get(
        "/api/backtest/league-edge-scan",
        params={"sport": "nfl", "min_bets": 10},
    )
    assert response.status_code == 200
    ranked = [
        row for row in response.json()["segments"]
        if row["selection"] in {"TrainingLeader", "HoldoutLeader"}
    ]
    assert [row["selection"] for row in ranked] == ["TrainingLeader", "HoldoutLeader"]
    assert ranked[0]["training"]["roi_percent"] > ranked[1]["training"]["roi_percent"]
    assert ranked[0]["holdout"]["roi_percent"] < ranked[1]["holdout"]["roi_percent"]


def test_odds_compare_returns_best_prices_and_per_book_no_vig_baselines():
    from app.models import MarketOddsSnapshot

    observed = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        quotes = [
            ("GB", -150, "DraftKings", "gb-dk"),
            ("CHI", 130, "DraftKings", "chi-dk"),
            ("GB", -145, "FanDuel", "gb-fd"),
            ("CHI", 125, "FanDuel", "chi-fd"),
            ("GB", -140, "BookB", "gb-b"),
        ]
        for selection, odds, book, record_id in quotes:
            db.add(MarketOddsSnapshot(
                event_key="espn:nfl:nfl:odds-compare", sport="nfl", league="NFL",
                event_start_at=observed + timedelta(days=1), market_type="moneyline",
                market_name="Moneyline", selection=selection, line_value=None,
                odds_american=odds, bookmaker=book, source="test",
                source_record_id=record_id, snapshot_type="update",
                observed_at=observed,
            ))
        db.add_all([
            MarketOddsSnapshot(
                event_key="espn:nfl:nfl:odds-compare", sport="nfl", league="NFL",
                event_start_at=observed + timedelta(days=1), market_type="spread",
                market_name="Point Spread", selection="CHI", line_value=-3.5,
                odds_american=-110, bookmaker="DraftKings", source="test",
                source_record_id="spread-chi", snapshot_type="update", observed_at=observed,
            ),
            MarketOddsSnapshot(
                event_key="espn:nfl:nfl:odds-compare", sport="nfl", league="NFL",
                event_start_at=observed + timedelta(days=1), market_type="spread",
                market_name="Point Spread", selection="GB", line_value=3.5,
                odds_american=-110, bookmaker="DraftKings", source="test",
                source_record_id="spread-gb", snapshot_type="update", observed_at=observed,
            ),
        ])
        db.add(MarketOddsSnapshot(
            event_key="espn:nfl:nfl:odds-compare", sport="nfl", league="NFL",
            event_start_at=observed + timedelta(days=1), market_type="moneyline",
            market_name="Moneyline", selection="GB", line_value=None,
            odds_american=-190, bookmaker="DraftKings", source="test",
            source_record_id="gb-dk-old", snapshot_type="update",
            observed_at=observed - timedelta(hours=2),
        ))
        db.commit()

    response = client.get("/api/odds/compare", params={
        "sport": "nfl", "event_key": "espn:nfl:nfl:odds-compare",
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["markets_returned"] == 2
    market = next(item for item in payload["markets"] if item["market_type"] == "moneyline")
    spread = next(item for item in payload["markets"] if item["market_type"] == "spread")
    assert len(spread["book_no_vig_baselines"]) == 1
    assert spread["book_no_vig_baselines"][0]["quotes_included"] == 2
    gb_best = next(item for item in market["best_prices"] if item["selection"] == "GB")
    chi_best = next(item for item in market["best_prices"] if item["selection"] == "CHI")
    assert gb_best["odds_american"] == -140
    assert gb_best["bookmaker"] == "BookB"
    assert gb_best["freshness"] == "stale"
    assert gb_best["quote_age_seconds"] > gb_best["freshness_limit_seconds"]
    assert chi_best["odds_american"] == 130
    assert chi_best["bookmaker"] == "DraftKings"
    assert market["books_with_quotes"] == 3
    assert len(market["book_no_vig_baselines"]) == 2
    dk = next(item for item in market["book_no_vig_baselines"] if item["bookmaker"] == "DraftKings")
    assert sum(dk["selections"].values()) == 100
    assert dk["overround_percent"] > 0
    assert dk["freshness"] == "stale"
    assert dk["oldest_quote_age_seconds"] > dk["freshness_limit_seconds"]
    assert "labeled fresh or stale" in payload["data_note"]


def test_soccer_no_vig_requires_all_three_moneyline_outcomes():
    from app.models import MarketOddsSnapshot

    observed = datetime.now(timezone.utc)
    with TestingSessionLocal() as db:
        for bookmaker, prices in [
            ("IncompleteBook", {"Home FC": 120, "Away FC": -110}),
            ("CompleteBook", {"Home FC": 120, "Away FC": -110, "Draw": 240}),
        ]:
            for selection, odds in prices.items():
                db.add(MarketOddsSnapshot(
                    event_key="espn:soccer:eng.1:three-way-check",
                    sport="soccer", league="eng.1",
                    event_start_at=observed + timedelta(days=1),
                    market_type="moneyline", market_name="Match Result",
                    selection=selection, line_value=None, odds_american=odds,
                    bookmaker=bookmaker, source="test",
                    source_record_id=f"{bookmaker}:{selection}",
                    snapshot_type="update", observed_at=observed,
                ))
        db.commit()

    response = client.get("/api/odds/compare", params={
        "sport": "soccer", "event_key": "espn:soccer:eng.1:three-way-check",
    })
    assert response.status_code == 200
    market = response.json()["markets"][0]
    assert [row["bookmaker"] for row in market["book_no_vig_baselines"]] == ["CompleteBook"]
    baseline = market["book_no_vig_baselines"][0]
    assert baseline["quotes_included"] == 3
    assert set(baseline["selections"]) == {"Home FC", "Away FC", "Draw"}


def test_odds_compare_does_not_drop_older_markets_when_feed_history_exceeds_old_query_cap():
    from app.models import MarketOddsSnapshot

    now = datetime.now(timezone.utc)
    target_event = "test:nfl:older-market"
    with TestingSessionLocal() as db:
        db.add_all([
            MarketOddsSnapshot(
                event_key=target_event, sport="nfl", league="NFL",
                event_start_at=now + timedelta(days=1), market_type="moneyline",
                market_name="Moneyline", selection="GB", line_value=None,
                odds_american=-150, bookmaker="TestBook", source="test",
                source_record_id="target-gb", snapshot_type="update",
                observed_at=now - timedelta(days=2),
            ),
            MarketOddsSnapshot(
                event_key=target_event, sport="nfl", league="NFL",
                event_start_at=now + timedelta(days=1), market_type="moneyline",
                market_name="Moneyline", selection="CHI", line_value=None,
                odds_american=130, bookmaker="TestBook", source="test",
                source_record_id="target-chi", snapshot_type="update",
                observed_at=now - timedelta(days=2),
            ),
        ])
        db.add_all(
            MarketOddsSnapshot(
                event_key=f"test:nfl:noise-{index}", sport="nfl", league="NFL",
                event_start_at=now + timedelta(days=1), market_type="moneyline",
                market_name="Moneyline", selection="Home", line_value=None,
                odds_american=-110, bookmaker="NoiseBook", source="test",
                source_record_id=f"noise-{index}", snapshot_type="update",
                observed_at=now - timedelta(minutes=1) + timedelta(seconds=index / 10000),
            )
            for index in range(5001)
        )
        db.commit()

    response = client.get("/api/odds/compare", params={"sport": "nfl"})
    assert response.status_code == 200
    target = next(
        market for market in response.json()["markets"]
        if market["event_key"] == target_event
    )
    assert len(target["best_prices"]) == 2
    assert len(target["book_no_vig_baselines"]) == 1
    assert target["book_no_vig_baselines"][0]["quotes_included"] == 2


def test_odds_quality_reports_bookmaker_market_freshness_and_event_coverage():
    from app.models import MarketOddsSnapshot
    now = datetime.now(timezone.utc)
    db = TestingSessionLocal()
    db.add_all([
        MarketOddsSnapshot(
            event_key="nfl:game-1", sport="nfl", league="NFL",
            market_type="moneyline", market_name="Moneyline", selection="Home",
            line_value=None, odds_american=-115, bookmaker="Book A", source="test",
            source_record_id="quality-1", snapshot_type="update",
            observed_at=now - timedelta(minutes=3),
        ),
        MarketOddsSnapshot(
            event_key="nfl:game-2", sport="nfl", league="NFL",
            market_type="moneyline", market_name="Moneyline", selection="Away",
            line_value=None, odds_american=105, bookmaker="Book A", source="test",
            source_record_id="quality-2", snapshot_type="update",
            observed_at=now - timedelta(minutes=2),
        ),
        MarketOddsSnapshot(
            event_key="nfl:game-3", sport="nfl", league="NFL",
            market_type="spread", market_name="Spread", selection="Home -3.5",
            line_value=-3.5, odds_american=-110, bookmaker="Book B", source="test",
            source_record_id="quality-3", snapshot_type="update",
            observed_at=now - timedelta(hours=2),
        ),
    ])
    db.commit()
    db.close()

    response = client.get("/api/odds/quality", params={"sport": "nfl", "freshness_seconds": 900})
    assert response.status_code == 200
    data = response.json()
    assert data["groups_returned"] == 2
    fresh = next(row for row in data["groups"] if row["bookmaker"] == "Book A")
    stale = next(row for row in data["groups"] if row["bookmaker"] == "Book B")
    assert fresh["freshness"] == "fresh"
    assert fresh["events_covered"] == 2
    assert fresh["quotes_stored"] == 2
    assert stale["freshness"] == "stale"

 
def test_pick_odds_snapshot_rejects_future_observation_timestamp():
    created = client.post("/api/picks", json=sample_pick(event_start_at=future_time(hours=4)))
    assert created.status_code == 201
    pick_id = created.json()["id"]
    response = client.post(f"/api/picks/{pick_id}/odds-snapshots", json={
        "bookmaker": "Book A", "odds_american": -115,
        "snapshot_type": "update", "observed_at": future_time(hours=1),
    })
    assert response.status_code == 400
    assert "future" in response.json()["detail"].lower()


def test_player_prop_baseline_deduplicates_before_applying_game_limit():
    from app.models import DataObservation

    base = datetime(2026, 9, 1, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        # More than the former 2,000-row cap belong to one event. The older
        # unique game must remain in the sample after event-level deduplication.
        for index in range(2005):
            db.add(DataObservation(
                sport="nfl", league="NFL", entity_type="player",
                entity_id="baseline-cap-player", entity_name="Baseline Cap Player",
                metric="receiving_yards", value_number=60 + (index % 3),
                unit="yards", source="nflverse",
                source_record_id=f"duplicate-latest-{index}",
                event_key="nfl:baseline-latest",
                observed_at=base + timedelta(days=14, seconds=index),
                context={"stat_scope": "game", "game_date": "2026-09-15"},
            ))
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="baseline-cap-player", entity_name="Baseline Cap Player",
            metric="receiving_yards", value_number=40, unit="yards",
            source="nflverse", source_record_id="older-unique-game",
            event_key="nfl:baseline-older", observed_at=base,
            context={"stat_scope": "game", "game_date": "2026-09-01"},
        ))
        db.commit()

    response = client.get(
        "/api/data/players/baseline-cap-player/prop-baseline",
        params={"sport": "nfl", "metric": "receiving_yards"},
    )
    assert response.status_code == 200
    assert response.json()["games_available"] == 2

def test_nfl_position_defense_deduplicates_before_query_limit():
    from app.models import DataObservation

    base = datetime(2026, 10, 1, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        # More duplicate snapshots than the endpoint's 30,000-row safety cap.
        # The older unique game must still survive because deduplication runs first.
        db.add_all(
            DataObservation(
                sport="nfl", league="NFL", entity_type="player",
                entity_id="duplicate-wr", entity_name="Duplicate WR",
                metric="receiving_yards", value_number=40 + (index % 2),
                unit="yards", source="nflverse",
                source_record_id=f"position-duplicate-{index}",
                event_key="nfl:position-latest",
                observed_at=base + timedelta(days=10, seconds=index),
                event_start_at=base + timedelta(days=10),
                context={"stat_scope":"game", "game_date":"2026-10-11",
                         "opponent_team_id":"DEF", "opponent_team":"Defense",
                         "position":"WR"},
            )
            for index in range(30005)
        )
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="older-wr", entity_name="Older WR",
            metric="receiving_yards", value_number=100, unit="yards",
            source="nflverse", source_record_id="position-older-unique",
            event_key="nfl:position-older", observed_at=base,
            event_start_at=base,
            context={"stat_scope":"game", "game_date":"2026-10-01",
                     "opponent_team_id":"DEF", "opponent_team":"Defense",
                     "position":"WR"},
        ))
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="target-player-cap", entity_name="Target",
            metric="receiving_yards", value_number=50, unit="yards",
            source="nflverse", source_record_id="position-target",
            event_key="nfl:position-latest", observed_at=base,
            event_start_at=base + timedelta(days=10),
            context={"stat_scope":"game", "opponent_team_id":"DEF",
                     "opponent_team":"Defense", "position":"FB"},
        ))
        db.commit()

    response = client.get(
        "/api/data/players/target-player-cap/prop-baseline",
        params={"sport":"nfl", "metric":"receiving_yards"},
    )
    assert response.status_code == 200
    defense = next(row for row in response.json()["opponent_position_defense"]
                   if row["team_id"] == "DEF")
    wr = next(row for row in defense["positions"] if row["position"] == "WR")
    assert wr["production_allowed"]["receiving_yards"]["games"] == 2
    assert wr["production_allowed"]["receiving_yards"]["average_allowed"] == 70



def test_prop_baseline_as_of_excludes_future_games_and_later_availability():
    from app.models import DataObservation

    cutoff = datetime(2026, 10, 15, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        for event_key, kickoff, yards, observed in (
            ("nfl:prior-game", datetime(2026, 10, 10, tzinfo=timezone.utc), 60, datetime(2026, 10, 11, tzinfo=timezone.utc)),
            # Deliberately make this future game's row appear observed before cutoff:
            # kickoff filtering must still prevent its outcome leaking into history.
            ("nfl:future-game", datetime(2026, 10, 20, tzinfo=timezone.utc), 180, datetime(2026, 10, 12, tzinfo=timezone.utc)),
        ):
            db.add(DataObservation(
                sport="nfl", league="NFL", entity_type="player",
                entity_id="asof-player", entity_name="As Of Receiver",
                metric="receiving_yards", value_number=yards, unit="yards",
                source="nflverse", source_record_id=f"{event_key}:player",
                event_key=event_key, event_start_at=kickoff, observed_at=observed,
                context={"stat_scope": "game", "opponent_team_id": "BBB",
                         "opponent_team": "Bears", "position": "WR"},
            ))
            db.add(DataObservation(
                sport="nfl", league="NFL", entity_type="team",
                entity_id="OFF", entity_name="Offense", metric="passing_yards",
                value_number=yards + 100, unit="yards", source="nflverse",
                source_record_id=f"{event_key}:team", event_key=event_key,
                event_start_at=kickoff, observed_at=observed,
                context={"stat_scope": "game", "opponent_team_id": "BBB",
                         "opponent_team": "Bears"},
            ))
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="asof-player", entity_name="As Of Receiver",
            metric="injury_status", value_text="questionable", value_number=None,
            source="nflverse", source_record_id="asof-injury-old",
            event_key="", event_start_at=None,
            observed_at=datetime(2026, 10, 14, tzinfo=timezone.utc),
            context={},
        ))
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="asof-player", entity_name="As Of Receiver",
            metric="injury_status", value_text="out", value_number=None,
            source="nflverse", source_record_id="asof-injury-new",
            event_key="", event_start_at=None,
            observed_at=datetime(2026, 10, 16, tzinfo=timezone.utc),
            context={},
        ))
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="asof-player", entity_name="As Of Receiver",
            metric="targets", value_number=5, unit="targets",
            source="nflverse", source_record_id="asof-prior-targets",
            event_key="nfl:prior-game", event_start_at=datetime(2026, 10, 10, tzinfo=timezone.utc),
            observed_at=datetime(2026, 10, 12, tzinfo=timezone.utc),
            context={"stat_scope": "game"},
        ))
        # A later correction for the prior game and an early-loaded future-game
        # workload row must both stay outside the point-in-time feature set.
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="asof-player", entity_name="As Of Receiver",
            metric="targets", value_number=9, unit="targets",
            source="nflverse", source_record_id="asof-prior-targets-late",
            event_key="nfl:prior-game", event_start_at=datetime(2026, 10, 10, tzinfo=timezone.utc),
            observed_at=datetime(2026, 10, 16, tzinfo=timezone.utc),
            context={"stat_scope": "game"},
        ))
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="asof-player", entity_name="As Of Receiver",
            metric="targets", value_number=99, unit="targets",
            source="nflverse", source_record_id="asof-future-targets",
            event_key="nfl:future-game", event_start_at=datetime(2026, 10, 20, tzinfo=timezone.utc),
            observed_at=datetime(2026, 10, 12, tzinfo=timezone.utc),
            context={"stat_scope": "game"},
        ))
        db.commit()

    response = client.get(
        "/api/data/players/asof-player/prop-baseline",
        params={"sport": "nfl", "metric": "receiving_yards",
                "line": 50, "as_of": "2026-10-15T00:00:00Z"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["point_in_time_mode"] is True
    assert data["as_of"] == "2026-10-15T00:00:00+00:00"
    assert data["games_available"] == 1
    assert data["workload"]["metric"] == "targets"
    assert data["workload"]["games_with_data"] == 1
    assert data["workload"]["last_5_average"] == 5.0
    assert data["recent_trend"] is None
    assert data["game_context"][0]["event_key"] == "nfl:prior-game"
    assert data["player_availability"]["injury_status"]["value"] == "questionable"
    assert data["opponent_defense"][0]["games_sampled"] == 1
    assert data["opponent_defense"][0]["offensive_production_allowed"]["passing_yards"]["average_allowed"] == 160


def test_prop_baseline_as_of_requires_timezone_aware_cutoff():
    response = client.get(
        "/api/data/players/any-player/prop-baseline",
        params={"sport": "nfl", "metric": "receiving_yards",
                "as_of": "2026-10-15T00:00:00"},
    )
    assert response.status_code == 422
    assert "timezone offset" in response.json()["detail"]


def test_nfl_prop_baseline_adds_recency_weighted_research_estimate_after_sample_gate():
    from app.models import DataObservation

    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    values = [30, 10, 25, 5, 20, 15, 10, 5]
    with TestingSessionLocal() as db:
        for index, value in enumerate(values):
            kickoff = base - timedelta(days=index * 7)
            db.add(DataObservation(
                sport="nfl", league="NFL", entity_type="player",
                entity_id="weighted-player", entity_name="Weighted Receiver",
                metric="receiving_yards", value_number=value, unit="yards",
                source="nflverse", source_record_id=f"weighted-game-{index}",
                event_key=f"nfl:weighted-game-{index}",
                event_start_at=kickoff, observed_at=kickoff + timedelta(hours=4),
                context={"stat_scope": "game", "game_date": kickoff.date().isoformat(),
                         "opponent_team_id": "BBB", "position": "WR"},
            ))
        db.commit()

    response = client.get(
        "/api/data/players/weighted-player/prop-baseline",
        params={"sport": "nfl", "metric": "receiving_yards", "line": 15, "limit": 20},
    )
    assert response.status_code == 200
    data = response.json()
    estimate = data["recency_weighted_baseline"]
    assert estimate["games_sampled"] == 8
    assert estimate["estimated_value"] == pytest.approx(16.928, abs=0.001)
    assert estimate["historical_weighted_over_rate_pct"] == pytest.approx(46.3, abs=0.1)
    assert estimate["historical_weighted_under_rate_pct"] == pytest.approx(44.6, abs=0.1)
    assert estimate["historical_weighted_push_rate_pct"] == pytest.approx(9.1, abs=0.1)
    assert estimate["weighted_standard_deviation"] == pytest.approx(9.266, abs=0.001)
    assert estimate["line_gap"] == pytest.approx(1.928, abs=0.001)
    assert estimate["line_distance_in_standard_deviations"] == pytest.approx(0.208, abs=0.001)
    assert estimate["one_sd_lower"] == pytest.approx(7.662, abs=0.001)
    assert estimate["one_sd_upper"] == pytest.approx(26.194, abs=0.001)
    assert estimate["recency_decay"] == 0.85
    assert "not calibrated future probabilities" in estimate["note"]


def test_nfl_prop_baseline_can_research_a_requested_upcoming_opponent():
    from app.models import DataObservation

    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="upcoming-target", entity_name="Target Receiver",
            metric="receiving_yards", value_number=75, unit="yards",
            source="nflverse", source_record_id="target-prior-game",
            event_key="nfl:target-prior-game", event_start_at=base,
            observed_at=base + timedelta(hours=4),
            context={"stat_scope": "game", "opponent_team_id": "OLD",
                     "opponent_team": "Old Opponent", "position": "WR"},
        ))
        for index, yards in enumerate((110, 90, 130)):
            kickoff = base - timedelta(days=7 * (index + 1))
            db.add(DataObservation(
                sport="nfl", league="NFL", entity_type="player",
                entity_id=f"bbb-wr-{index}", entity_name=f"BBB Receiver {index}",
                metric="receiving_yards", value_number=yards, unit="yards",
                source="nflverse", source_record_id=f"bbb-wr-{index}-game",
                event_key=f"nfl:bbb-defense-game-{index}", event_start_at=kickoff,
                observed_at=kickoff + timedelta(hours=4),
                context={"stat_scope": "game", "opponent_team_id": "BBB",
                         "opponent_team": "Bears", "position": "WR"},
            ))
        db.commit()

    response = client.get(
        "/api/data/players/upcoming-target/prop-baseline",
        params={"sport": "nfl", "metric": "receiving_yards",
                "opponent_team_id": "BBB"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["requested_opponent_team_id"] == "BBB"
    assert data["requested_opponent_matchup_found"] is True
    bears = next(item for item in data["opponent_position_defense"] if item["team_id"] == "BBB")
    wr = next(item for item in bears["positions"] if item["position"] == "WR")
    assert wr["production_allowed"]["receiving_yards"]["games"] == 3
    assert wr["production_allowed"]["receiving_yards"]["average_allowed"] == 110.0


def test_nfl_prop_baseline_builds_paired_receiving_yards_opportunity_scenario():
    from app.models import DataObservation

    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        for index in range(9):
            kickoff = base - timedelta(days=7 * index)
            common = {
                "sport": "nfl", "league": "NFL", "entity_type": "player",
                "entity_id": "scenario-receiver", "entity_name": "Scenario Receiver",
                "unit": "count", "source": "nflverse",
                "event_key": f"nfl:scenario-game-{index}", "event_start_at": kickoff,
                "observed_at": kickoff + timedelta(hours=4),
                "context": {"stat_scope": "game", "game_date": kickoff.date().isoformat()},
            }
            db.add(DataObservation(
                **common, metric="receiving_yards", value_number=60 + index * 2,
                source_record_id=f"scenario-yards-{index}",
            ))
            if index != 1:
                db.add(DataObservation(
                    **common, metric="targets", value_number=8 + index,
                    source_record_id=f"scenario-targets-{index}",
                ))
        db.commit()

    response = client.get(
        "/api/data/players/scenario-receiver/prop-baseline",
        params={"sport": "nfl", "metric": "receiving_yards"},
    )
    assert response.status_code == 200
    scenario = response.json()["opportunity_scenario"]
    assert scenario["production_metric"] == "receiving_yards"
    assert scenario["opportunity_metric"] == "targets"
    assert scenario["paired_games"] == 8
    assert scenario["recent_window_paired_games"] == 4
    assert scenario["recency_weighted_production_per_opportunity"] == pytest.approx(
        sum(((60 + index * 2) / (8 + index)) * (0.85 ** index)
            for index in range(9) if index != 1)
        / sum(0.85 ** index for index in range(9) if index != 1),
        abs=0.00005,
    )
    assert scenario["recent_opportunities_per_game"] == pytest.approx(10.25)
    assert scenario["scenario_value"] == pytest.approx(
        scenario["recency_weighted_production_per_opportunity"] * 10.25,
        abs=0.001,
    )
    assert "not a calibrated projection" in scenario["note"]


def test_nfl_rushing_scenario_prefers_more_complete_opportunity_feed():
    from app.models import DataObservation

    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        for index in range(8):
            kickoff = base - timedelta(days=7 * index)
            common = {
                "sport": "nfl", "league": "NFL", "entity_type": "player",
                "entity_id": "scenario-runner", "entity_name": "Scenario Runner",
                "unit": "count", "source": "nflverse",
                "event_key": f"nfl:rush-scenario-game-{index}", "event_start_at": kickoff,
                "observed_at": kickoff + timedelta(hours=4),
                "context": {"stat_scope": "game", "game_date": kickoff.date().isoformat()},
            }
            db.add(DataObservation(
                **common, metric="rushing_yards", value_number=50 + index,
                source_record_id=f"scenario-rush-yards-{index}",
            ))
            db.add(DataObservation(
                **common, metric="rushing_attempts", value_number=12 + index,
                source_record_id=f"scenario-rush-attempts-{index}",
            ))
            if index < 2:
                db.add(DataObservation(
                    **common, metric="carries", value_number=12 + index,
                    source_record_id=f"scenario-carries-{index}",
                ))
        db.commit()

    response = client.get(
        "/api/data/players/scenario-runner/prop-baseline",
        params={"sport": "nfl", "metric": "rushing_yards"},
    )
    assert response.status_code == 200
    scenario = response.json()["opportunity_scenario"]
    assert scenario["opportunity_metric"] == "rushing_attempts"
    assert scenario["paired_games"] == 8

def test_nfl_prop_baseline_exposes_each_available_workload_signal():
    from app.models import DataObservation

    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        for index in range(6):
            kickoff = base - timedelta(days=7 * index)
            event_key = f"nfl:workload-game-{index}"
            observed = kickoff + timedelta(hours=4)
            common = {
                "sport": "nfl", "league": "NFL", "entity_type": "player",
                "entity_id": "workload-target", "entity_name": "Workload Receiver",
                "unit": "count", "source": "nflverse",
                "event_key": event_key, "event_start_at": kickoff,
                "observed_at": observed,
                "context": {"stat_scope": "game", "game_date": kickoff.date().isoformat()},
            }
            db.add(DataObservation(
                **common, metric="receiving_yards", value_number=40 + index,
                source_record_id=f"workload-yards-{index}",
            ))
            db.add(DataObservation(
                **common, metric="snap_pct", value_number=80 - index * 5,
                source_record_id=f"workload-snaps-{index}",
            ))
            if index != 0:
                db.add(DataObservation(
                    **common, metric="targets", value_number=10 - index,
                    source_record_id=f"workload-targets-{index}",
                ))
        db.commit()

    response = client.get(
        "/api/data/players/workload-target/prop-baseline",
        params={"sport": "nfl", "metric": "receiving_yards"},
    )
    assert response.status_code == 200
    data = response.json()
    signals = data["workload_signals"]
    assert signals["snap_pct"]["games_with_data"] == 6
    assert signals["snap_pct"]["last_5_average"] == pytest.approx(70)
    assert signals["snap_pct"]["previous_5_average"] == 55
    assert signals["snap_pct"]["recent_window_games_with_data"] == 5
    assert signals["snap_pct"]["previous_window_games_with_data"] == 1
    assert signals["snap_pct"]["difference"] is None
    assert signals["snap_pct"]["direction"] is None
    assert signals["snap_pct"]["comparison_ready"] is False
    assert signals["targets"]["recent_window_games_with_data"] == 4
    assert signals["targets"]["last_5_average"] == pytest.approx(7.5)
    assert signals["targets"]["difference"] is None
    assert data["workload"]["metric"] == "snap_pct"
    assert data["workload"]["comparison_ready"] is False


def test_nfl_opportunity_walk_forward_backtest_uses_only_pre_kickoff_features():
    from app.models import DataObservation

    base = datetime(2026, 8, 1, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        for index in range(10):
            kickoff = base + timedelta(days=7 * index)
            common = {
                "sport": "nfl", "league": "NFL", "entity_type": "player",
                "entity_id": "walk-forward-player", "entity_name": "Walk Forward Receiver",
                "unit": "count", "source": "nflverse",
                "event_key": f"nfl:walk-forward-{index}", "event_start_at": kickoff,
                "observed_at": kickoff + timedelta(hours=4),
                "context": {"stat_scope": "game", "game_date": kickoff.date().isoformat()},
            }
            db.add(DataObservation(
                **common, metric="receiving_yards", value_number=50 + index * 2,
                source_record_id=f"walk-forward-yards-{index}",
            ))
            db.add(DataObservation(
                **common, metric="targets", value_number=8 + index % 3,
                source_record_id=f"walk-forward-targets-{index}",
            ))
        # A late correction to the oldest game's targets arrives after the
        # ninth game's kickoff; it must not leak into that game's prediction.
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="walk-forward-player", entity_name="Walk Forward Receiver",
            metric="targets", value_number=99, unit="count", source="nflverse",
            source_record_id="walk-forward-late-correction",
            event_key="nfl:walk-forward-0", event_start_at=base,
            observed_at=base + timedelta(days=7 * 8, hours=1),
            context={"stat_scope": "game"},
        ))
        db.commit()

    response = client.get(
        "/api/backtest/nfl-opportunity-scenarios",
        params={"player_id": "walk-forward-player", "metric": "receiving_yards"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["evaluation_count"] == 2
    first = data["predictions"][0]
    assert first["event_key"] == "nfl:walk-forward-8"
    assert first["prior_production_games"] == 8
    assert first["prior_paired_games"] == 8
    assert first["recent_paired_games"] == 5
    assert first["feature_cutoff"] == first["event_start_at"]
    assert data["baseline"]["mae"] is not None
    assert data["opportunity_scenario"]["mae"] is not None
    assert data["comparison"]["mae_improvement_pct"] is not None
    assert data["comparison"]["opportunity_lower_error_games"] >= 0
    assert data["comparison"]["baseline_lower_or_equal_error_games"] + data["comparison"]["opportunity_lower_error_games"] == data["evaluation_count"]
    assert "not a betting ROI" in data["warning"]


def test_nfl_walk_forward_chooses_rushing_opportunity_feed_with_best_coverage():
    from app.models import DataObservation

    base = datetime(2026, 8, 1, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        for index in range(9):
            kickoff = base + timedelta(days=7 * index)
            common = {
                "sport": "nfl", "league": "NFL", "entity_type": "player",
                "entity_id": "walk-forward-runner", "entity_name": "Walk Forward Runner",
                "unit": "count", "source": "nflverse",
                "event_key": f"nfl:walk-forward-rush-{index}", "event_start_at": kickoff,
                "observed_at": kickoff + timedelta(hours=4),
                "context": {"stat_scope": "game", "game_date": kickoff.date().isoformat()},
            }
            db.add(DataObservation(
                **common, metric="rushing_yards", value_number=70 + index,
                source_record_id=f"walk-forward-rush-yards-{index}",
            ))
            db.add(DataObservation(
                **common, metric="rushing_attempts", value_number=14 + index,
                source_record_id=f"walk-forward-rush-attempts-{index}",
            ))
            if index < 2:
                db.add(DataObservation(
                    **common, metric="carries", value_number=14 + index,
                    source_record_id=f"walk-forward-carries-{index}",
                ))
        db.commit()

    response = client.get(
        "/api/backtest/nfl-opportunity-scenarios",
        params={"player_id": "walk-forward-runner", "metric": "rushing_yards"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["evaluation_count"] == 1
    assert data["predictions"][0]["opportunity_metric"] == "rushing_attempts"
    assert data["predictions"][0]["prior_paired_games"] == 8

def test_nfl_walk_forward_preserves_true_game_age_when_workload_is_missing():
    from app.models import DataObservation

    base = datetime(2026, 8, 1, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        for index in range(10):
            kickoff = base + timedelta(days=7 * index)
            common = {
                "sport": "nfl", "league": "NFL", "entity_type": "player",
                "entity_id": "walk-forward-gap-runner", "entity_name": "Gap Runner",
                "unit": "count", "source": "nflverse",
                "event_key": f"nfl:walk-forward-gap-{index}", "event_start_at": kickoff,
                "observed_at": kickoff + timedelta(hours=4),
                "context": {"stat_scope": "game", "game_date": kickoff.date().isoformat()},
            }
            db.add(DataObservation(
                **common, metric="rushing_yards", value_number=20 + index * 10,
                source_record_id=f"walk-forward-gap-yards-{index}",
            ))
            # One older workload gap must not compress the age of later pairs.
            if index != 2:
                db.add(DataObservation(
                    **common, metric="rushing_attempts", value_number=10,
                    source_record_id=f"walk-forward-gap-attempts-{index}",
                ))
        db.commit()

    response = client.get(
        "/api/backtest/nfl-opportunity-scenarios",
        params={"player_id": "walk-forward-gap-runner", "metric": "rushing_yards"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["evaluation_count"] == 1
    first = data["predictions"][0]
    assert first["event_key"] == "nfl:walk-forward-gap-9"
    assert first["prior_paired_games"] == 8
    assert first["recent_paired_games"] == 5
    paired_game_ages = [(index, 8 - index) for index in [8, 7, 6, 5, 4, 3, 1, 0]]
    weights = [0.85 ** game_age for _, game_age in paired_game_ages]
    expected_efficiency = sum(
        ((20 + index * 10) / 10) * weight
        for (index, _), weight in zip(paired_game_ages, weights)
    ) / sum(weights)
    assert first["opportunity_scenario"] == round(expected_efficiency * 10, 3)




def test_nfl_daily_slate_exposes_schedule_and_explicit_odds_coverage(monkeypatch):
    from app.models import MarketOddsSnapshot

    kickoff = datetime(2027, 1, 3, 18, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(main_module, "espn_scoreboard", lambda sport, date_value: {
        "provider": "espn_public_data",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "source_url": "https://example.test/scoreboard",
        "data": {"events": [{
            "id": "slate-test-123",
            "name": "Green Bay Packers at Chicago Bears",
            "date": kickoff.isoformat(),
            "competitions": [{
                "status": {"type": {"description": "Scheduled", "completed": False}},
                "competitors": [
                    {"homeAway": "home", "team": {"id": "CHI", "displayName": "Chicago Bears"}},
                    {"homeAway": "away", "team": {"id": "GB", "displayName": "Green Bay Packers"}},
                ],
                "venue": {"fullName": "Soldier Field"},
            }],
        }]},
    })
    with TestingSessionLocal() as db:
        db.add(MarketOddsSnapshot(
            event_key="espn:nfl:nfl:slate-test-123", sport="nfl", league="NFL",
            event_start_at=kickoff, market_type="moneyline", market_name="Moneyline",
            selection="Green Bay Packers", line_value=None, odds_american=115,
            bookmaker="TestBook", source="test", source_record_id="slate-quote-1",
            snapshot_type="update", observed_at=kickoff - timedelta(hours=2),
        ))
        # Older market types must not disappear behind a fixed newest-100 quote cap.
        db.add(MarketOddsSnapshot(
            event_key="espn:nfl:nfl:slate-test-123", sport="nfl", league="NFL",
            event_start_at=kickoff, market_type="total", market_name="Total",
            selection="Over", line_value=44.5, odds_american=-110,
            bookmaker="TestBook", source="test", source_record_id="slate-total-old",
            snapshot_type="update", observed_at=kickoff - timedelta(days=10),
        ))
        # Alternate total from the same bookmaker must remain a distinct quote.
        db.add(MarketOddsSnapshot(
            event_key="espn:nfl:nfl:slate-test-123", sport="nfl", league="NFL",
            event_start_at=kickoff, market_type="total", market_name="Total",
            selection="Over", line_value=45.5, odds_american=-115,
            bookmaker="TestBook", source="test", source_record_id="slate-total-alt",
            snapshot_type="update", observed_at=kickoff - timedelta(days=9),
        ))
        for index in range(105):
            db.add(MarketOddsSnapshot(
                event_key="espn:nfl:nfl:slate-test-123", sport="nfl", league="NFL",
                event_start_at=kickoff, market_type="moneyline", market_name="Moneyline",
                selection=f"Test selection {index}", line_value=None, odds_american=100,
                bookmaker=f"TestBook-{index}", source="test",
                source_record_id=f"slate-extra-{index}", snapshot_type="update",
                observed_at=kickoff - timedelta(minutes=index),
            ))
        db.commit()

    response = client.get("/api/analysis/nfl-slate", params={"date": "2027-01-03"})
    assert response.status_code == 200
    data = response.json()
    assert data["event_count"] == 1
    event = data["events"][0]
    assert event["home_team"]["id"] == "CHI"
    assert event["away_team"]["id"] == "GB"
    assert event["venue"] == "Soldier Field"
    assert event["odds_coverage"]["has_moneyline"] is True
    assert event["odds_coverage"]["has_total"] is True
    assert event["odds_coverage"]["stored_quote_count"] == 108
    assert event["odds_coverage"]["market_quote_counts"]["moneyline"] == 106
    assert event["odds_coverage"]["market_quote_counts"]["total"] == 2
    assert event["odds_coverage"]["bookmakers_by_market"]["total"] == ["TestBook"]
    assert event["odds_coverage"]["newest_quote_at"] is not None
    assert event["odds_coverage"]["has_spread"] is False
    assert event["model_status"] == "research_only_not_ranked"


def test_nfl_prop_baseline_estimate_is_available_without_a_sportsbook_line():
    from app.models import DataObservation

    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    values = [20, 10, 30, 15, 25, 5, 18, 12]
    with TestingSessionLocal() as db:
        for index, value in enumerate(values):
            kickoff = base - timedelta(days=index * 7)
            db.add(DataObservation(
                sport="nfl", league="NFL", entity_type="player",
                entity_id="line-free-player", entity_name="Line Free Receiver",
                metric="receiving_yards", value_number=value, unit="yards",
                source="nflverse", source_record_id=f"line-free-{index}",
                event_key=f"nfl:line-free-{index}", event_start_at=kickoff,
                observed_at=kickoff + timedelta(hours=4),
                context={"stat_scope": "game", "game_date": kickoff.date().isoformat()},
            ))
        db.commit()

    response = client.get(
        "/api/data/players/line-free-player/prop-baseline",
        params={"sport": "nfl", "metric": "receiving_yards"},
    )
    assert response.status_code == 200
    estimate = response.json()["recency_weighted_baseline"]
    assert estimate is not None
    assert estimate["games_sampled"] == 8
    assert estimate["estimated_value"] is not None
    assert estimate["weighted_standard_deviation"] is not None
    assert estimate["historical_weighted_over_rate_pct"] is None
    assert estimate["historical_weighted_under_rate_pct"] is None
    assert estimate["line_gap"] is None




def test_nfl_red_zone_td_signal_deduplicates_snapshots_and_excludes_future_games():
    from app.models import DataObservation

    base = datetime.now(timezone.utc) - timedelta(days=2)
    with TestingSessionLocal() as db:
        for index in range(7):
            kickoff = base - timedelta(days=7 * (6 - index))
            common = {
                "sport": "nfl", "league": "NFL", "entity_type": "player",
                "entity_id": "signal-dedupe-wr", "entity_name": "Signal Dedupe Receiver",
                "unit": "count", "source": "nflverse",
                "event_key": f"nfl:signal-dedupe-game-{index}",
                "event_start_at": kickoff,
                "observed_at": kickoff + timedelta(hours=4),
                "context": {"stat_scope": "game", "position": "WR"},
            }
            db.add(DataObservation(
                **common, metric="red_zone_targets",
                value_number=0 if index < 3 else 2,
                source_record_id=f"signal-dedupe-rz-{index}",
            ))
            db.add(DataObservation(
                **common, metric="red_zone_carries", value_number=0,
                source_record_id=f"signal-dedupe-carries-{index}",
            ))
            db.add(DataObservation(
                **common, metric="rushing_tds", value_number=0,
                source_record_id=f"signal-dedupe-rush-td-{index}",
            ))
            db.add(DataObservation(
                **common, metric="receiving_tds",
                value_number=1 if index == 6 else 0,
                source_record_id=f"signal-dedupe-rec-td-{index}",
            ))

        # A stale copy must not replace the corrected zero-opportunity value.
        stale = DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="signal-dedupe-wr", entity_name="Signal Dedupe Receiver",
            metric="red_zone_targets", value_number=9, unit="count",
            source="nflverse", source_record_id="signal-dedupe-stale",
            event_key="nfl:signal-dedupe-game-2",
            event_start_at=base - timedelta(days=7 * 4),
            observed_at=base - timedelta(days=7 * 4) + timedelta(hours=1),
            context={"stat_scope": "game", "position": "WR"},
        )
        db.add(stale)
        future_at = datetime.now(timezone.utc) + timedelta(days=7)
        db.add(DataObservation(
            sport="nfl", league="NFL", entity_type="player",
            entity_id="signal-dedupe-wr", entity_name="Signal Dedupe Receiver",
            metric="receiving_tds", value_number=1, unit="count",
            source="nflverse", source_record_id="signal-dedupe-future",
            event_key="nfl:signal-dedupe-future", event_start_at=future_at,
            observed_at=datetime.now(timezone.utc),
            context={"stat_scope": "game", "position": "WR"},
        ))
        db.commit()

    response = client.get(
        "/api/backtest/nfl-red-zone-td-signal",
        params={"prior_games": 3, "opportunity_threshold": 1},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["players_evaluated"] == 1
    assert payload["prediction_rows"] == 4
    assert payload["low_prior_usage"]["samples"] == 2
    assert payload["low_prior_usage"]["average_prior_red_zone_opportunities_per_game"] == 0.334
    assert payload["high_prior_usage"]["samples"] == 2
    assert payload["high_prior_usage"]["next_game_td_rate_pct"] == 50.0

def test_nfl_red_zone_td_signal_backtest_uses_only_prior_games_and_reports_usage_buckets():
    from app.models import DataObservation

    base = datetime.now(timezone.utc) - timedelta(days=2)
    with TestingSessionLocal() as db:
        for index in range(12):
            kickoff = base - timedelta(days=7 * (11 - index))
            common = {
                "sport": "nfl", "league": "NFL", "entity_type": "player",
                "entity_id": "signal-wr", "entity_name": "Signal Receiver",
                "unit": "count", "source": "nflverse",
                "event_key": f"nfl:signal-game-{index}",
                "event_start_at": kickoff,
                "observed_at": kickoff + timedelta(hours=4),
                "context": {"stat_scope": "game", "position": "WR"},
            }
            # Early games have low usage; later games have high usage.
            red_zone_usage = 0 if index < 5 else 2
            db.add(DataObservation(
                **common, metric="red_zone_targets", value_number=red_zone_usage,
                source_record_id=f"signal-rz-{index}",
            ))
            db.add(DataObservation(
                **common, metric="red_zone_carries", value_number=0,
                source_record_id=f"signal-carries-{index}",
            ))
            db.add(DataObservation(
                **common, metric="receiving_tds", value_number=1 if index >= 10 else 0,
                source_record_id=f"signal-td-{index}",
            ))
        db.commit()

    response = client.get("/api/backtest/nfl-red-zone-td-signal")
    assert response.status_code == 200
    payload = response.json()
    assert payload["method"] == "walk_forward_prior_game_opportunity_buckets"
    assert payload["players_evaluated"] == 1
    assert payload["prediction_rows"] == 7
    assert payload["low_prior_usage"]["samples"] == 3
    assert payload["low_prior_usage"]["next_game_td_rate_pct"] == 0.0
    assert payload["high_prior_usage"]["samples"] == 4
    assert payload["high_prior_usage"]["next_game_td_rate_pct"] == 50.0
    assert payload["high_minus_low_td_rate_percentage_points"] == 50.0
    assert "not a calibrated touchdown probability" in payload["warning"]


def test_nfl_touchdown_research_aggregates_rushing_and_receiving_and_excludes_future_games():
    from app.models import DataObservation

    base = datetime.now(timezone.utc) - timedelta(days=2)
    with TestingSessionLocal() as db:
        for index in range(8):
            kickoff = base - timedelta(days=7 * index)
            common = {
                "sport": "nfl", "league": "NFL", "entity_type": "player",
                "entity_id": "td-wr", "entity_name": "Touchdown Receiver",
                "unit": "count", "source": "nflverse",
                "event_key": f"nfl:td-wr-game-{index}",
                "event_start_at": kickoff,
                "observed_at": kickoff + timedelta(hours=4),
                "context": {"stat_scope": "game", "position": "WR"},
            }
            db.add(DataObservation(
                **common, metric="receiving_tds",
                value_number=1 if index in (0, 2, 4) else 0,
                source_record_id=f"td-wr-rec-{index}",
            ))
            db.add(DataObservation(
                **common, metric="rushing_tds",
                value_number=1 if index == 0 else 0,
                source_record_id=f"td-wr-rush-{index}",
            ))
            for metric, value in (
                ("red_zone_targets", 1 if index < 5 else 0),
                ("red_zone_carries", 0),
                ("inside_5_targets", 1 if index == 0 else 0),
                ("inside_5_carries", 0),
                ("goal_to_go_targets", 1 if index == 0 else 0),
                ("goal_to_go_carries", 0),
            ):
                db.add(DataObservation(
                    **common, metric=metric, value_number=value,
                    source_record_id=f"td-wr-{metric}-{index}",
                ))
        future = dict(
            sport="nfl", league="NFL", entity_type="player", entity_id="td-wr",
            entity_name="Touchdown Receiver", metric="receiving_tds", value_number=9,
            unit="count", source="nflverse", event_key="nfl:td-wr-future",
            event_start_at=datetime.now(timezone.utc) + timedelta(days=2),
            observed_at=datetime.now(timezone.utc),
            context={"stat_scope": "game", "position": "WR"},
            source_record_id="td-wr-future",
        )
        db.add(DataObservation(**future))
        db.commit()

    response = client.get("/api/analysis/nfl-touchdown-research")
    assert response.status_code == 200
    payload = response.json()
    player = payload["players"][0]
    assert player["player_id"] == "td-wr"
    assert player["games_sampled"] == 8
    assert player["total_rushing_receiving_tds"] == 4
    assert player["games_with_td"] == 3
    assert player["total_rushing_tds"] == 1
    assert player["total_receiving_tds"] == 3
    assert player["position_rank"] == 1
    assert payload["position_counts"]["WR"] == 1
    assert player["historical_td_scoring_rate_pct"] == 37.5
    assert player["last_five_tds"] == 4
    assert player["last_five_games_with_td"] == 3
    assert player["last_five_scoring_rate_pct"] == 60.0
    assert player["last_ten_games_with_td"] == 3
    assert player["last_ten_scoring_rate_pct"] == 37.5
    assert player["opportunity_games_sampled"] == 8
    assert player["season_red_zone_targets"] == 5
    assert player["last_five_red_zone_targets"] == 5
    assert player["season_inside_5_targets"] == 1
    assert player["last_ten_goal_to_go_targets"] == 1
    assert "not an anytime-touchdown probability" in payload["warning"]


def test_nfl_player_projection_leaderboard_ranks_receivers_from_targets_and_yards():
    from app.models import DataObservation

    base = datetime.now(timezone.utc) - timedelta(days=2)
    with TestingSessionLocal() as db:
        for player_id, name, yards_per_target in (
            ("leader-wr", "High Usage Receiver", 10.0),
            ("second-wr", "Second Receiver", 6.0),
        ):
            for index in range(8):
                kickoff = base - timedelta(days=7 * index)
                common = {
                    "sport": "nfl", "league": "NFL", "entity_type": "player",
                    "entity_id": player_id, "entity_name": name,
                    "unit": "count", "source": "nflverse",
                    "event_key": f"nfl:{player_id}-game-{index}",
                    "event_start_at": kickoff,
                    "observed_at": kickoff + timedelta(hours=4),
                    "context": {"stat_scope": "game", "position": "WR"},
                }
                db.add(DataObservation(
                    **common, metric="receiving_yards",
                    value_number=yards_per_target * 8,
                    source_record_id=f"{player_id}-yards-{index}",
                ))
                db.add(DataObservation(
                    **common, metric="targets", value_number=8,
                    source_record_id=f"{player_id}-targets-{index}",
                ))
        db.commit()

    response = client.get(
        "/api/analysis/nfl-player-projections",
        params={"metric": "receiving_yards", "limit": 10},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["model_status"] == "research_only_not_betting_recommendations"
    assert data["eligible_players_before_limit"] == 2
    assert data["players"][0]["player_id"] == "leader-wr"
    assert data["players"][0]["rank"] == 1
    assert data["players"][0]["estimated_value"] == pytest.approx(80.0)
    assert data["players"][0]["opportunity_metric"] == "targets"
    assert data["players"][0]["paired_games"] == 8
    assert "probability" not in data["players"][0]
    assert "not calibrated" in data["warning"]


def test_nfl_player_projection_leaderboard_uses_pass_attempts_for_passing_yards():
    from app.models import DataObservation

    base = datetime.now(timezone.utc) - timedelta(days=2)
    with TestingSessionLocal() as db:
        for index in range(8):
            kickoff = base - timedelta(days=7 * index)
            common = {
                "sport": "nfl", "league": "NFL", "entity_type": "player",
                "entity_id": "feature-qb", "entity_name": "Feature Quarterback",
                "unit": "count", "source": "nflverse",
                "event_key": f"nfl:feature-qb-game-{index}",
                "event_start_at": kickoff,
                "observed_at": kickoff + timedelta(hours=4),
                "context": {"stat_scope": "game", "position": "QB"},
            }
            db.add(DataObservation(
                **common, metric="passing_yards", value_number=240 + index * 5,
                source_record_id=f"feature-qb-yards-{index}",
            ))
            db.add(DataObservation(
                **common, metric="attempts", value_number=30,
                source_record_id=f"feature-qb-attempts-{index}",
            ))
        db.commit()

    response = client.get(
        "/api/analysis/nfl-player-projections",
        params={"metric": "passing_yards", "limit": 10},
    )
    assert response.status_code == 200
    player = response.json()["players"][0]
    assert player["player_id"] == "feature-qb"
    assert player["position"] == "QB"
    assert player["opportunity_metric"] == "attempts"
    assert player["paired_games"] == 8
    assert player["recent_opportunities_per_game"] == pytest.approx(30.0)
    assert player["recent_production_per_game"] == pytest.approx(250.0)
    assert player["usage_change_pct_vs_previous_five"] == pytest.approx(0.0)
    assert player["efficiency_stddev_per_opportunity"] > 0
    assert player["efficiency_cv_pct"] > 0
    assert player["production_stddev_per_game"] > 0
    assert player["production_cv_pct"] > 0
    assert player["estimated_value"] > 240


def test_nfl_player_projection_leaderboard_rejects_unsupported_metrics():
    response = client.get(
        "/api/analysis/nfl-player-projections",
        params={"metric": "receiving_tds"},
    )
    assert response.status_code == 422


def test_nfl_player_projection_leaderboard_uses_carries_for_rushing_yards():
    from app.models import DataObservation

    base = datetime.now(timezone.utc) - timedelta(days=2)
    with TestingSessionLocal() as db:
        for index in range(8):
            kickoff = base - timedelta(days=7 * index)
            common = {
                "sport": "nfl", "league": "NFL", "entity_type": "player",
                "entity_id": "feature-rb", "entity_name": "Feature Running Back",
                "unit": "count", "source": "nflverse",
                "event_key": f"nfl:feature-rb-game-{index}",
                "event_start_at": kickoff,
                "observed_at": kickoff + timedelta(hours=4),
                "context": {"stat_scope": "game", "position": "RB"},
            }
            db.add(DataObservation(
                **common, metric="rushing_yards", value_number=80,
                source_record_id=f"feature-rb-yards-{index}",
            ))
            db.add(DataObservation(
                **common, metric="carries", value_number=16,
                source_record_id=f"feature-rb-carries-{index}",
            ))
        db.commit()

    response = client.get(
        "/api/analysis/nfl-player-projections",
        params={"metric": "rushing_yards", "limit": 10},
    )
    assert response.status_code == 200
    player = response.json()["players"][0]
    assert player["player_id"] == "feature-rb"
    assert player["position"] == "RB"
    assert player["opportunity_metric"] == "carries"
    assert player["estimated_value"] == pytest.approx(80.0)
    assert player["recent_opportunities_per_game"] == pytest.approx(16.0)

def test_player_model_readiness_reports_numeric_coverage_by_sport_league_and_metric():
    from app.models import DataObservation

    observed = datetime.now(timezone.utc) - timedelta(hours=1)
    start = observed - timedelta(days=1)
    with TestingSessionLocal() as db:
        db.add_all([
            DataObservation(
                sport="nfl", league="NFL", event_key="nfl:coverage-1",
                event_start_at=start, entity_type="player", entity_id="wr-1",
                entity_name="Test Receiver", metric="receiving_yards",
                value_number=84.5, source="test-feed", source_record_id="cov-1",
                observed_at=observed, context={"stat_scope": "game"},
            ),
            DataObservation(
                sport="nfl", league="NFL", event_key="nfl:coverage-1",
                event_start_at=start, entity_type="player", entity_id="wr-1",
                entity_name="Test Receiver", metric="targets",
                value_number=9, source="test-feed", source_record_id="cov-2",
                observed_at=observed, context={"stat_scope": "game"},
            ),
            DataObservation(
                sport="nhl", league="NHL", event_key="nhl:coverage-1",
                event_start_at=start, entity_type="player", entity_id="skater-1",
                entity_name="Test Skater", metric="shots",
                value_number=4, source="test-feed", source_record_id="cov-3",
                observed_at=observed, context={"stat_scope": "game"},
            ),
            DataObservation(
                sport="nfl", league="NFL", event_key="nfl:season-aggregate",
                event_start_at=start, entity_type="player", entity_id="wr-season",
                entity_name="Season Aggregate", metric="receiving_yards",
                value_number=900, source="test-feed", source_record_id="cov-season",
                observed_at=observed, context={"stat_scope": "season"},
            ),
            DataObservation(
                sport="nfl", league="NFL", event_key="nfl:coverage-1",
                event_start_at=start, entity_type="event", entity_id="event-1",
                entity_name="Test Game", metric="game_status",
                value_number=None, value_text="Final", source="test-feed",
                source_record_id="cov-4", observed_at=observed, context={},
            ),
        ])
        db.commit()

    response = client.get("/api/analysis/player-model-readiness")
    assert response.status_code == 200
    payload = response.json()
    sports = {item["sport"]: item for item in payload["sports_with_numeric_player_data"]}
    assert set(sports) == {"nfl", "nhl"}
    assert sports["nfl"]["distinct_metrics"] == ["receiving_yards", "targets"]
    assert sports["nfl"]["leagues_with_player_data"] == 1
    nfl_yards = next(
        item for item in payload["coverage"]
        if item["sport"] == "nfl" and item["metric"] == "receiving_yards"
    )
    assert nfl_yards["observation_count"] == 2
    assert nfl_yards["game_level_observation_count"] == 1
    assert nfl_yards["game_level_player_count"] == 1
    assert nfl_yards["game_level_event_count"] == 1
    assert nfl_yards["latest_game_at"] == start.isoformat()
    assert all(item["observation_count"] == 1 for item in payload["coverage"] if item["metric"] != "receiving_yards")
    assert "ncaab" in payload["sports_not_yet_observed"]
    assert "do not prove complete seasons" in payload["model_readiness_note"]


def test_elo_walk_forward_backtest_uses_chronological_holdout_only():
    from types import SimpleNamespace
    rows = []
    base = datetime(2025, 1, 1, tzinfo=timezone.utc)
    for index in range(40):
        start = base + timedelta(days=index)
        home, away = ("A", "B") if index % 2 == 0 else ("B", "A")
        home_score, away_score = (1, 1) if index == 30 else ((3, 1) if index % 3 else (1, 2))
        event = f"walk-{index}"
        for metric, entity, number, value_text in [
            ("game_status", event, None, "Final"),
            ("home_score", home, home_score, None),
            ("away_score", away, away_score, None),
        ]:
            rows.append(SimpleNamespace(
                event_key=event, metric=metric, entity_id=entity, entity_name=entity,
                value_number=number, value_text=value_text,
                observed_at=start + timedelta(hours=3), event_start_at=start,
            ))
    result = main_module.evaluate_elo_walk_forward(rows, minimum_training_games=5, holdout_games=10)
    assert result["status"] == "evaluated"
    assert result["training_games"] == 30
    assert result["evaluated_games"] == 10
    assert result["brier_score"] >= 0
    assert result["coin_flip_baseline_brier_score"] >= 0
    assert result["decisive_games"] == 9
    assert result["tie_games"] == 1
    assert result["directional_accuracy_percent"] <= 100
    assert 0 <= result["expected_calibration_error"] <= 1
    assert result["calibration_bins"]
    assert sum(bucket["games"] for bucket in result["calibration_bins"]) == 10
    assert result["eligible_for_pick_ranking"] if "eligible_for_pick_ranking" in result else True
    assert result["predictions"][0]["event_start_at"] == (base + timedelta(days=30)).isoformat()
    assert "only earlier completed games" in result["note"]



def test_elo_walk_forward_simultaneous_games_do_not_leak_results_into_predictions():
    from types import SimpleNamespace

    base = datetime(2025, 1, 1, tzinfo=timezone.utc)
    rows = []
    for index in range(32):
        start = base + timedelta(days=index if index < 30 else 30)
        event = f"same-kickoff-{index}"
        home, away = "A", "B"
        home_score, away_score = ((3, 1) if index % 2 == 0 else (1, 2))
        for metric, entity, number, value_text in [
            ("game_status", event, None, "Final"),
            ("home_score", home, home_score, None),
            ("away_score", away, away_score, None),
        ]:
            rows.append(SimpleNamespace(
                event_key=event, metric=metric, entity_id=entity, entity_name=entity,
                value_number=number, value_text=value_text,
                observed_at=start + timedelta(hours=3), event_start_at=start,
            ))

    result = main_module.evaluate_elo_walk_forward(rows, minimum_training_games=5, holdout_games=2)
    assert result["status"] == "evaluated"
    assert result["evaluated_games"] == 2
    assert result["predictions"][0]["event_start_at"] == result["predictions"][1]["event_start_at"]
    assert result["predictions"][0]["home_probability_percent"] == result["predictions"][1]["home_probability_percent"]

def test_elo_walk_forward_holdout_boundary_keeps_entire_simultaneous_slate_together():
    from types import SimpleNamespace

    base = datetime(2025, 1, 1, tzinfo=timezone.utc)
    rows = []
    for index in range(33):
        start = base + timedelta(days=index if index < 30 else 30)
        event = f"boundary-slate-{index}"
        home, away = "A", "B"
        home_score, away_score = ((3, 1) if index % 2 == 0 else (1, 2))
        for metric, entity, number, value_text in [
            ("game_status", event, None, "Final"),
            ("home_score", home, home_score, None),
            ("away_score", away, away_score, None),
        ]:
            rows.append(SimpleNamespace(
                event_key=event, metric=metric, entity_id=entity, entity_name=entity,
                value_number=number, value_text=value_text,
                observed_at=start + timedelta(hours=3), event_start_at=start,
            ))

    # The nominal two-game holdout begins inside a three-game simultaneous slate.
    result = main_module.evaluate_elo_walk_forward(rows, minimum_training_games=5, holdout_games=2)
    assert result["status"] == "evaluated"
    assert result["training_games"] == 30
    assert result["evaluated_games"] == 3
    assert result["holdout_games_requested"] == 2
    assert result["holdout_games_actual"] == 3
    assert len({item["event_start_at"] for item in result["predictions"]}) == 1
    assert len({item["home_probability_percent"] for item in result["predictions"]}) == 1


def test_elo_backtest_bounds_scan_to_most_recent_event_kickoffs():
    class EmptyResult:
        def scalars(self):
            return self

        def all(self):
            return []

    class CapturingSession:
        statement = None

        def execute(self, statement):
            self.statement = statement
            return EmptyResult()

    db = CapturingSession()
    result = main_module.get_elo_walk_forward_backtest(
        sport="nfl", league=None, minimum_training_games=5, holdout_games=100, db=db,
    )
    sql = str(db.statement.compile(compile_kwargs={"literal_binds": True})).lower()
    assert "order by data_observations.event_start_at desc nulls last" in sql
    assert "data_observations.observed_at desc" in sql
    assert "limit 100000" in sql
    assert result["status"] == "insufficient_history"


def test_elo_walk_forward_backtest_refuses_too_small_history():
    from types import SimpleNamespace
    result = main_module.evaluate_elo_walk_forward([], minimum_training_games=5, holdout_games=10)
    assert result["status"] == "insufficient_history"
    assert result["evaluated_games"] == 0


def test_nfl_play_by_play_ignores_out_of_range_field_position_for_red_zone_props():
    rows = data_sources.normalize_nfl_rows("play_by_play", [
        {"season": 2026, "week": 12, "game_id": "2026_12_GB_CHI",
         "game_date": "2026-11-29", "posteam": "GB", "defteam": "CHI",
         "yardline_100": -2, "pass_attempt": 1, "receiver_player_id": "WR1",
         "receiver_player_name": "Wide Receiver"},
        {"season": 2026, "week": 12, "game_id": "2026_12_GB_CHI",
         "game_date": "2026-11-29", "posteam": "GB", "defteam": "CHI",
         "yardline_100": 101, "rush_attempt": 1, "rusher_player_id": "RB1",
         "rusher_player_name": "Running Back"},
    ], observed_at="2026-12-20T12:00:00+00:00")
    values = {(row["entity_id"], row["metric"]): row["value_number"] for row in rows}
    assert values[("WR1", "red_zone_targets")] == 0
    assert values[("WR1", "inside_5_targets")] == 0
    assert values[("RB1", "red_zone_carries")] == 0
    assert values[("RB1", "inside_5_carries")] == 0
