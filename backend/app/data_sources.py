"""Free public sports-data source registry and lightweight live scoreboard adapters.

These adapters intentionally expose source attribution and limitations. They do not
pretend that every sport has the same depth of free data.
"""
from datetime import datetime, timezone
from csv import DictReader
from io import StringIO
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import json
import math
import os
import re

PROVIDERS = [
    {
        "id": "open_meteo",
        "name": "Open-Meteo",
        "sports": ["baseball", "football", "soccer", "tennis", "golf", "outdoor_events"],
        "data": ["hourly_temperature", "feels_like", "humidity", "precipitation_probability", "precipitation", "wind_speed", "wind_gusts", "weather_code"],
        "access": "No API key; free API access is for non-commercial use",
        "freshness": "Forecast updates as weather models update; forecast horizon up to 16 days",
        "limitations": "Requires venue latitude/longitude and CC BY 4.0 attribution. Commercial API use requires a commercial plan or permission; verify terms before monetizing.",
        "kind": "weather_api",
        "url": "https://open-meteo.com/en/docs",
    },
    {
        "id": "mlb_stats_api",
        "name": "MLB Stats API",
        "sports": ["baseball"],
        "data": ["schedules", "scores", "teams", "rosters", "players", "game_feeds", "historical_stats", "player_season_stats", "player_game_logs"],
        "access": "No API key",
        "freshness": "Live and historical endpoints; verify individual feed update times",
        "limitations": "MLB only. Review MLB terms and attribution requirements before commercial use.",
        "kind": "live_api",
        "url": "https://statsapi.mlb.com",
    },
    {
        "id": "sportscore",
        "name": "SportScore",
        "sports": ["soccer", "basketball", "cricket", "tennis"],
        "data": ["fixtures", "live_scores", "match_details", "standings", "top_scorers", "player_profiles", "basketball_player_leaders", "team_leaders", "tournament_brackets", "match_trackers"],
        "access": "No API key on attribution tier",
        "freshness": "Responses documented as edge-cached for about 60 seconds",
        "limitations": "Requires visible SportScore attribution link. Coverage and available player stats vary by sport.",
        "kind": "live_api",
        "url": "https://sportscore.com/developers/",
    },
    {
        "id": "sportsdataverse",
        "name": "SportsDataverse",
        "sports": ["nfl", "nba", "wnba", "mlb", "nhl", "college_sports", "soccer", "international_basketball", "international_hockey"],
        "data": ["historical_play_by_play", "box_scores", "schedules", "rosters", "models"],
        "access": "Free open-source datasets and Python packages",
        "freshness": "Primarily historical / periodically updated datasets; not a guaranteed live odds feed",
        "limitations": "Coverage differs by league and season. Check dataset license and update cadence.",
        "kind": "open_data",
        "url": "https://github.com/sportsdataverse/sportsdataverse-py",
    },
    {
        "id": "nflverse",
        "name": "nflverse",
        "sports": ["nfl"],
        "data": ["play_by_play", "weekly_player_stats", "weekly_team_stats", "rosters", "injury_reports", "depth_charts", "schedules", "historical_lines"],
        "access": "Free public CSV releases; no API key",
        "freshness": "Schedules update frequently on game days; injuries, rosters and depth charts update on scheduled source workflows",
        "limitations": "Community-maintained data, not a licensed live odds feed. Availability depends on source publication and corrections; verify timestamps.",
        "kind": "open_data",
        "url": "https://github.com/nflverse/nflverse-data",
    },
    {
        "id": "ncaa_api",
        "name": "NCAA.com community API",
        "sports": ["ncaab"],
        "data": ["scores", "schedules", "rankings", "team_stats", "player_stats", "brackets", "game_details"],
        "access": "Free public community-hosted API; no API key",
        "freshness": "Depends on NCAA.com publication and community service availability",
        "limitations": "Unofficial wrapper around NCAA.com pages; current OpenAPI documents a public limit of 5 requests per second per IP, while the README may be older. Host our own instance if reliability becomes a problem.",
        "kind": "community_api",
        "url": "https://github.com/henrygd/ncaa-api",
    },
    {
        "id": "nhl_web_api",
        "name": "NHL Web API",
        "sports": ["nhl"],
        "data": ["scores", "schedules", "standings", "rosters", "boxscores", "play_by_play", "player_profiles", "skater_leaders", "goalie_leaders"],
        "access": "Public no-key endpoints currently accessible",
        "freshness": "Live game and schedule data; endpoint behavior and availability can change",
        "limitations": "Undocumented public web endpoints, not a contractual commercial API. Verify usage terms and stability before monetization.",
        "kind": "public_web_api",
        "url": "https://api-web.nhle.com/v1",
    },
    {
        "id": "espn_public_data",
        "name": "ESPN public scoreboard and odds endpoints",
        "sports": ["nfl", "ncaab", "nhl", "mlb", "nba", "wnba", "college_basketball", "college_hockey", "ahl", "pwhl", "international_soccer", "international_basketball"],
        "data": ["scoreboards", "schedules", "scores", "moneylines", "spreads", "totals", "game_summaries"],
        "access": "Public endpoints currently accessible without an API key",
        "freshness": "Scores and odds update as ESPN publishes them; no service-level guarantee",
        "limitations": "Undocumented endpoints, not an official supported developer API or guaranteed commercial data license. Coverage/bookmakers/markets vary by event; verify terms before monetization.",
        "kind": "public_web_api",
        "url": "https://site.api.espn.com",
    },
    {
        "id": "sportapi_ai",
        "name": "SportAPI",
        "sports": ["soccer", "international_soccer", "basketball", "international_basketball", "hockey", "international_hockey"],
        "data": ["fixtures", "live_scores", "results", "standings", "teams", "rosters", "lineups", "match_events", "team_stats", "player_stats", "box_scores", "league_leaders"],
        "access": "Free API key; published free tier allows 1,000 requests/day and 7,000/month",
        "freshness": "Provider states football live scores refresh every minute and basketball scores every five minutes; hockey games include live state",
        "limitations": "No bookmaker odds. Coverage depth differs by league; some lower competitions provide only scores/status. Keep the API key server-side and verify current terms/attribution requirements before monetization.",
        "kind": "live_api",
        "url": "https://sportapi.ai/docs",
    },
    {
        "id": "statsbomb_open_data",
        "name": "StatsBomb Open Data",
        "sports": ["soccer"],
        "data": ["historical_match_events", "shots", "passes", "lineups", "selected_360_data"],
        "access": "Free open data",
        "freshness": "Historical selected competitions only",
        "limitations": "Non-commercial license; not suitable as a commercial production feed without permission.",
        "kind": "open_data",
        "url": "https://github.com/statsbomb/open-data",
    },
]


class ProviderError(Exception):
    pass


def _get_json(url: str, timeout: float = 8.0) -> Any:
    request = Request(url, headers={"User-Agent": "EdgewisePicks/0.1 (sports data research)"})
    try:
        with urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise ProviderError(f"Provider returned HTTP {response.status}.")
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise ProviderError(f"Provider returned HTTP {exc.code}.") from exc
    except (URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ProviderError("Provider could not be reached or returned invalid JSON.") from exc



ESPN_LEAGUES = {
    "nfl": ("football", "nfl"),
    "ncaab": ("basketball", "mens-college-basketball"),
    "nhl": ("hockey", "nhl"),
    "mlb": ("baseball", "mlb"),
}




SPORTAPI_SPORTS = {"soccer", "basketball", "hockey"}


def _get_sportapi_json(path: str, timeout: float = 12.0) -> Any:
    """Call SportAPI with a server-side key; never expose credentials in returned data."""
    api_key = os.getenv("SPORTAPI_API_KEY", "").strip()
    if not api_key:
        raise ProviderError("SportAPI is not configured yet. Add SPORTAPI_API_KEY to the backend's secret settings after creating a free key.")
    if not path.startswith("/") or ".." in path:
        raise ValueError("Invalid SportAPI resource path.")
    url = "https://sportapi.ai/api" + path
    request = Request(url, headers={"User-Agent": "EdgewisePicks/0.1", "X-Api-Key": api_key})
    try:
        with urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise ProviderError(f"SportAPI returned HTTP {response.status}.")
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        if exc.code == 401:
            raise ProviderError("SportAPI rejected the configured key. Check SPORTAPI_API_KEY.") from exc
        if exc.code == 429:
            raise ProviderError("SportAPI free-tier request limit was reached. Wait for the quota reset.") from exc
        raise ProviderError(f"SportAPI returned HTTP {exc.code}.") from exc
    except (URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ProviderError("SportAPI could not be reached or returned invalid JSON.") from exc


def sportapi_leagues(sport: str) -> dict:
    """Return SportAPI's current league catalog for soccer, basketball or hockey."""
    if sport not in SPORTAPI_SPORTS:
        raise ValueError("SportAPI supports soccer, basketball and hockey.")
    path = {"soccer": "/leagues", "basketball": "/basketball/leagues", "hockey": "/hockey/leagues"}[sport]
    payload = _get_sportapi_json(path)
    return {"provider": "sportapi_ai", "sport": sport,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "source_url": "https://sportapi.ai/api" + path,
            "attribution_required": True, "data": payload,
            "note": "League availability and statistic depth vary. This source does not provide bookmaker odds."}


def sportapi_scoreboard(sport: str, date_value: str, league: str | None = None,
                        timezone_name: str = "America/Chicago") -> dict:
    """Fetch a date scoreboard for soccer, basketball or hockey."""
    if sport not in SPORTAPI_SPORTS:
        raise ValueError("SportAPI supports soccer, basketball and hockey.")
    try:
        datetime.strptime(date_value, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("Date must use YYYY-MM-DD format.") from exc
    params = {"tz": timezone_name}
    if league:
        params["league"] = league
    query = "?" + urlencode(params)
    path = {
        "soccer": f"/fixtures/date/{date_value}{query}",
        "basketball": f"/basketball/games/date/{date_value}{query}",
        "hockey": f"/hockey/games/date/{date_value}{query}",
    }[sport]
    payload = _get_sportapi_json(path)
    return {"provider": "sportapi_ai", "sport": sport, "league_filter": league,
            "date": date_value, "timezone": timezone_name,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "source_url": "https://sportapi.ai/api" + path,
            "attribution_required": True, "data": payload,
            "note": "SportAPI does not provide bookmaker odds. Live/statistical coverage varies by league."}


def normalize_sportapi_scoreboard(payload: dict, sport: str, observed_at: str | None = None) -> list[dict]:
    """Normalize SportAPI soccer, basketball and hockey fixtures to Edgewise observations."""
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    items = payload.get("data", []) if isinstance(payload, dict) else []
    rows = []
    for game in items:
        if not isinstance(game, dict):
            continue
        game_id = str(game.get("id") or game.get("fixture_id") or "")
        if not game_id:
            continue
        league_obj = game.get("league") or game.get("competition") or {}
        if isinstance(league_obj, dict):
            league = str(league_obj.get("slug") or league_obj.get("name") or league_obj.get("id") or "unknown")
            league_name = league_obj.get("name") or league
        else:
            league = str(league_obj or "unknown")
            league_name = league
        event_key = f"sportapi:{sport}:{league}:{game_id}"
        start = game.get("start") or game.get("kickoff") or game.get("date") or game.get("datetime")
        status = game.get("status") or game.get("state") or "Scheduled"
        if isinstance(status, dict):
            status = status.get("short") or status.get("name") or status.get("description") or "Scheduled"
        home = game.get("home") or game.get("home_team") or {}
        away = game.get("away") or game.get("away_team") or {}
        rows.append({"sport": sport, "league": league, "event_key": event_key, "event_start_at": start,
            "entity_type": "event", "entity_id": game_id,
            "entity_name": f"{away.get('name', 'Away')} at {home.get('name', 'Home')}",
            "metric": "game_status", "value_number": None, "value_text": str(status), "unit": "",
            "source": "sportapi_ai", "source_record_id": f"{event_key}:status", "observed_at": timestamp,
            "context": {"league_name": league_name, "stage": game.get("stage"), "round": game.get("round")}})
        for side, team in (("home", home), ("away", away)):
            if not isinstance(team, dict):
                continue
            team_id = str(team.get("id") or team.get("slug") or team.get("name") or "")
            if not team_id:
                continue
            raw_score = team.get("score")
            try:
                score = float(raw_score) if raw_score not in (None, "") else None
            except (TypeError, ValueError):
                score = None
            if score is None:
                continue
            rows.append({"sport": sport, "league": league, "event_key": event_key, "event_start_at": start,
                "entity_type": "team", "entity_id": team_id, "entity_name": team.get("name") or team_id,
                "metric": f"{side}_score", "value_number": score, "value_text": None,
                "unit": "goals" if sport in {"soccer", "hockey"} else "points",
                "source": "sportapi_ai", "source_record_id": f"{event_key}:{side}_score",
                "observed_at": timestamp, "context": {"team_slug": team.get("slug"), "periods": team.get("periods")}})
    return rows



ESPN_SPORT_CATEGORIES = {"football", "basketball", "hockey", "baseball", "soccer"}
ESPN_SOCCER_LEAGUES = {
    "all": "All ESPN-covered soccer", "eng.1": "England Premier League", "eng.2": "England Championship",
    "eng.3": "England League One", "eng.4": "England League Two", "esp.1": "Spain La Liga",
    "esp.2": "Spain Segunda", "ger.1": "Germany Bundesliga", "ger.2": "Germany 2. Bundesliga",
    "ita.1": "Italy Serie A", "ita.2": "Italy Serie B", "fra.1": "France Ligue 1",
    "fra.2": "France Ligue 2", "ned.1": "Netherlands Eredivisie", "ned.2": "Netherlands Eerste Divisie",
    "sco.1": "Scotland Premiership", "sco.2": "Scotland Championship", "por.1": "Portugal Primeira Liga",
    "bra.1": "Brazil Serie A", "arg.1": "Argentina Primera", "mex.1": "Mexico Liga MX",
    "usa.1": "MLS", "usa.nwsl": "NWSL", "uefa.champions": "UEFA Champions League",
    "uefa.europa": "UEFA Europa League", "uefa.europa.conf": "UEFA Conference League",
    "uefa.wchampions": "Women's Champions League", "fifa.world": "FIFA World Cup",
    "conmebol.libertadores": "Copa Libertadores",
    "ned.3": "Netherlands Tweede Divisie", "sco.3": "Scotland League One",
    "sco.4": "Scotland League Two", "bel.1": "Belgium Pro League",
    "aut.1": "Austria Bundesliga", "gre.1": "Greece Super League",
    "tur.1": "Turkey Super Lig", "den.1": "Denmark Superliga",
    "nor.1": "Norway Eliteserien", "swe.1": "Sweden Allsvenskan",
    "cyp.1": "Cyprus First Division", "irl.1": "Ireland Premier Division",
    "rus.1": "Russia Premier League", "ksa.1": "Saudi Pro League",
    "jpn.1": "Japan J.League", "chn.1": "China Super League",
    "ind.1": "India Super League", "tha.1": "Thailand League 1",
    "mys.1": "Malaysia Super League", "idn.1": "Indonesia Super League",
    "sgp.1": "Singapore Premier League", "aus.1": "Australia A-League Men",
    "eng.w.1": "England Women's Super League", "esp.w.1": "Spain Liga F",
    "fra.w.1": "France Premiere Ligue", "ned.w.1": "Netherlands Women's Eredivisie",
    "caf.champions": "CAF Champions League", "caf.confed": "CAF Confederation Cup",
    "rsa.1": "South Africa Premiership", "nga.1": "Nigeria Professional League",
    "gha.1": "Ghana Premier League", "afc.champions": "AFC Champions League Elite",
}
ESPN_OTHER_LEAGUES = {
    "basketball": {"nba": "NBA", "wnba": "WNBA", "mens-college-basketball": "NCAA Men", "womens-college-basketball": "NCAA Women", "euroleague": "EuroLeague", "acb": "Spanish ACB", "nbl": "Australian NBL"},
    "hockey": {"nhl": "NHL", "ahl": "AHL", "mens-college-hockey": "NCAA Men's Hockey", "pwhl": "PWHL"},
    "baseball": {"mlb": "MLB", "college-baseball": "NCAA Baseball", "kbo": "KBO"},
    "football": {"nfl": "NFL", "college-football": "NCAA Football", "cfl": "CFL"},
}


def espn_league_scoreboard(sport_category: str, league_code: str, date_value: str | None = None) -> dict:
    """Fetch a public ESPN scoreboard for a named domestic or international league."""
    if sport_category not in ESPN_SPORT_CATEGORIES:
        raise ValueError("Unsupported ESPN sport category.")
    if not re.fullmatch(r"[a-z0-9.-]{2,50}", league_code):
        raise ValueError("Invalid ESPN league code.")
    known = league_code in ESPN_SOCCER_LEAGUES if sport_category == "soccer" else league_code in ESPN_OTHER_LEAGUES.get(sport_category, {})
    if not known:
        raise ValueError("League code is not in the current Edgewise coverage catalog.")
    params = "?dates=" + date_value.replace("-", "") if date_value else ""
    url = f"https://site.api.espn.com/apis/site/v2/sports/{sport_category}/{league_code}/scoreboard{params}"
    payload = _get_json(url)
    return {"provider": "espn_public_data", "sport": sport_category, "league": league_code,
            "league_name": ESPN_SOCCER_LEAGUES.get(league_code) or ESPN_OTHER_LEAGUES.get(sport_category, {}).get(league_code),
            "checked_at": datetime.now(timezone.utc).isoformat(), "source_url": url,
            "attribution_required": True, "data": payload,
            "note": "Undocumented public ESPN endpoint; coverage, odds and commercial reuse are not guaranteed."}


def normalize_espn_scoreboard(payload: dict, sport: str, league: str, observed_at: str | None = None) -> list[dict]:
    """Normalize ESPN events and team scores into the common observation store."""
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    rows = []
    for event in payload.get("events", []) if isinstance(payload, dict) else []:
        if not isinstance(event, dict):
            continue
        event_id = str(event.get("id") or "")
        if not event_id:
            continue
        competition = (event.get("competitions") or [{}])[0]
        status_obj = competition.get("status") or event.get("status") or {}
        status_type = status_obj.get("type") or {}
        status_text = status_type.get("description") or status_type.get("detail") or status_type.get("name") or "scheduled"
        start = event.get("date")
        event_key = f"espn:{sport}:{league}:{event_id}"
        rows.append({"sport": sport, "league": league, "event_key": event_key, "event_start_at": start,
            "entity_type": "event", "entity_id": event_id, "entity_name": event.get("name") or event_id,
            "metric": "game_status", "value_number": None, "value_text": str(status_text), "unit": "",
            "source": "espn_public_data", "source_record_id": f"{event_key}:status", "observed_at": timestamp,
            "context": {"league": league, "completed": bool(status_type.get("completed"))}})
        for competitor in competition.get("competitors", []):
            if not isinstance(competitor, dict):
                continue
            team = competitor.get("team") or {}
            team_id = str(team.get("id") or team.get("abbreviation") or team.get("displayName") or "")
            if not team_id:
                continue
            side = "home" if competitor.get("homeAway") == "home" else "away"
            raw_score = competitor.get("score")
            try:
                score = float(raw_score) if raw_score not in (None, "") else None
            except (TypeError, ValueError):
                score = None
            if score is None:
                continue
            rows.append({"sport": sport, "league": league, "event_key": event_key, "event_start_at": start,
                "entity_type": "team", "entity_id": team_id, "entity_name": team.get("displayName") or team_id,
                "metric": f"{side}_score", "value_number": score, "value_text": None, "unit": "points_or_goals",
                "source": "espn_public_data", "source_record_id": f"{event_key}:{side}_score", "observed_at": timestamp,
                "context": {"side": side, "team_abbreviation": team.get("abbreviation")}})
    return rows


def espn_scoreboard(sport: str, date_value: str | None = None) -> dict:
    """Fetch ESPN's public scoreboard for an in-season priority sport."""
    if sport not in ESPN_LEAGUES:
        raise ValueError("ESPN scoreboard sport must be nfl, ncaab, nhl or mlb.")
    espn_sport, league = ESPN_LEAGUES[sport]
    params = f"?dates={date_value.replace('-', '')}" if date_value else ""
    url = f"https://site.api.espn.com/apis/site/v2/sports/{espn_sport}/{league}/scoreboard{params}"
    payload = _get_json(url)
    return {
        "provider": "espn_public_data", "sport": sport, "league": league,
        "checked_at": datetime.now(timezone.utc).isoformat(), "source_url": url,
        "attribution_required": True, "data": payload,
        "note": "Undocumented public ESPN endpoint. Event coverage, odds availability and reuse rights are not guaranteed.",
    }



def espn_league_event_odds(sport_category: str, league_code: str, event_id: str) -> dict:
    """Fetch ESPN odds for an event in a non-default or international league."""
    if sport_category not in ESPN_SPORT_CATEGORIES:
        raise ValueError("Unsupported ESPN sport category.")
    if not event_id.isdigit():
        raise ValueError("ESPN event id must contain digits only.")
    known = league_code in ESPN_SOCCER_LEAGUES if sport_category == "soccer" else league_code in ESPN_OTHER_LEAGUES.get(sport_category, {})
    if not known:
        raise ValueError("League code is not in the current Edgewise coverage catalog.")
    url = (f"https://sports.core.api.espn.com/v2/sports/{sport_category}/leagues/{league_code}"
           f"/events/{event_id}/competitions/{event_id}/odds")
    payload = _get_json(url)
    resolved = []
    for item in payload.get("items", []) if isinstance(payload, dict) else []:
        if not isinstance(item, dict):
            continue
        provider = item.get("provider") or {}
        if item.get("$ref") and not provider.get("name"):
            try:
                item = _get_json(item["$ref"].replace("http://", "https://", 1))
            except ProviderError:
                continue
        resolved.append(item)
    return {"provider": "espn_public_data", "sport": sport_category, "league": league_code,
            "event_id": event_id, "checked_at": datetime.now(timezone.utc).isoformat(),
            "source_url": url, "attribution_required": True, "data": {"items": resolved},
            "note": "Public undocumented ESPN odds benchmark. Some leagues/events have no odds; no quote is inferred."}


def espn_event_odds(sport: str, event_id: str) -> dict:
    """Fetch current odds items for one ESPN event; dereference provider records when needed."""
    if sport not in ESPN_LEAGUES:
        raise ValueError("ESPN odds sport must be nfl, ncaab, nhl or mlb.")
    if not event_id.isdigit():
        raise ValueError("ESPN event id must contain digits only.")
    espn_sport, league = ESPN_LEAGUES[sport]
    url = (
        f"https://sports.core.api.espn.com/v2/sports/{espn_sport}/leagues/{league}"
        f"/events/{event_id}/competitions/{event_id}/odds"
    )
    payload = _get_json(url)
    items = payload.get("items", []) if isinstance(payload, dict) else []
    resolved = []
    for item in items:
        if not isinstance(item, dict):
            continue
        provider = item.get("provider") or {}
        if item.get("$ref") and not provider.get("name"):
            ref_url = item["$ref"].replace("http://", "https://", 1)
            try:
                item = _get_json(ref_url)
            except ProviderError:
                continue
        resolved.append(item)
    return {
        "provider": "espn_public_data", "sport": sport, "event_id": event_id,
        "checked_at": datetime.now(timezone.utc).isoformat(), "source_url": url,
        "attribution_required": True, "data": {"items": resolved},
        "note": "ESPN odds are a public, undocumented benchmark feed. A game may have no posted lines, and bookmaker/market coverage varies.",
    }


def _american_price(value) -> int | None:
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or not number.is_integer():
        return None
    price = int(number)
    return price if price != 0 and 100 <= abs(price) <= 100000 else None


def normalize_espn_odds(payload: dict, sport: str, event_id: str,
                        home_team: str = "Home", away_team: str = "Away",
                        event_start_at: str | None = None,
                        observed_at: str | None = None,
                        league_code: str | None = None) -> list[dict]:
    """Convert supported ESPN moneyline, spread and total quotes into standard rows."""
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    items = payload.get("items", []) if isinstance(payload, dict) else []
    league_name = league_code or ESPN_LEAGUES[sport][1]
    event_key = f"espn:{sport}:{league_name}:{event_id}"
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        provider = item.get("provider") or {}
        bookmaker = str(provider.get("name") or "ESPN odds provider")
        home_odds = item.get("homeTeamOdds") or {}
        away_odds = item.get("awayTeamOdds") or {}
        home_price = _american_price(home_odds.get("moneyLine"))
        away_price = _american_price(away_odds.get("moneyLine"))
        if home_price is not None:
            rows.append(_espn_odds_row(
                sport, event_key, event_start_at, "moneyline", "Moneyline",
                home_team, None, home_price, bookmaker, timestamp, league_name,
            ))
        if away_price is not None:
            rows.append(_espn_odds_row(
                sport, event_key, event_start_at, "moneyline", "Moneyline",
                away_team, None, away_price, bookmaker, timestamp, league_name,
            ))
        draw_odds = item.get("drawOdds") or {}
        draw_price = _american_price(draw_odds.get("moneyLine"))
        if draw_price is not None:
            rows.append(_espn_odds_row(
                sport, event_key, event_start_at, "moneyline", "Moneyline",
                "Draw", None, draw_price, bookmaker, timestamp, league_name,
            ))
        spread_details = str(item.get("details") or "")
        spread_match = re.search(r"^(.+?)\s+([+-]?\d+(?:\.\d+)?)$", spread_details.strip())
        spread_value = item.get("spread")
        if spread_match or spread_value is not None:
            favored_label = spread_match.group(1).strip().lower() if spread_match else ""
            try:
                parsed_spread = float(spread_match.group(2)) if spread_match else abs(float(spread_value))
            except (TypeError, ValueError):
                parsed_spread = None
            if parsed_spread is not None and math.isfinite(parsed_spread):
                # Prefer explicit provider favorite flags: ESPN's details string may use
                # abbreviations while the caller supplies full team names.
                home_favorite = home_odds.get("favorite") is True
                away_favorite = away_odds.get("favorite") is True
                if home_favorite != away_favorite:
                    favorite_side = "home" if home_favorite else "away"
                else:
                    home_key, away_key = home_team.lower(), away_team.lower()
                    if favored_label and (home_key in favored_label or favored_label in home_key):
                        favorite_side = "home"
                    elif favored_label and (away_key in favored_label or favored_label in away_key):
                        favorite_side = "away"
                    else:
                        favorite_side = None
                if favorite_side == "home":
                    home_line, away_line = -abs(parsed_spread), abs(parsed_spread)
                elif favorite_side == "away":
                    away_line, home_line = -abs(parsed_spread), abs(parsed_spread)
                else:
                    home_line = away_line = None
                if home_line is not None:
                    for selection, line, price in (
                        (home_team, home_line, _american_price(home_odds.get("spreadOdds"))),
                        (away_team, away_line, _american_price(away_odds.get("spreadOdds"))),
                    ):
                        if price is not None:
                            rows.append(_espn_odds_row(
                                sport, event_key, event_start_at, "spread", "Point Spread",
                                selection, line, price, bookmaker, timestamp, league_name,
                            ))
        total = item.get("overUnder")
        if total is not None:
            try:
                total_line = float(total)
            except (TypeError, ValueError):
                total_line = None
            if total_line is not None and math.isfinite(total_line):
                for selection, price in (
                    ("Over", _american_price(item.get("overOdds"))),
                    ("Under", _american_price(item.get("underOdds"))),
                ):
                    if price is not None:
                        rows.append(_espn_odds_row(
                            sport, event_key, event_start_at, "total", "Game Total",
                            selection, total_line, price, bookmaker, timestamp, league_name,
                        ))
    return rows


def _espn_odds_row(sport, event_key, event_start_at, market_type, market_name,
                   selection, line_value, odds_american, bookmaker, observed_at, league=None):
    safe_line = "none" if line_value is None else str(line_value)
    # Stable quote identity across polling intervals; persist_market_odds
    # appends the observation timestamp only when a price change is recorded.
    source_id = f"{event_key}:{bookmaker}:{market_type}:{selection}:{safe_line}"
    return {
        "sport": sport, "league": league or ESPN_LEAGUES[sport][1], "event_key": event_key,
        "event_start_at": event_start_at, "market_type": market_type,
        "market_name": market_name, "selection": selection,
        "line_value": line_value, "odds_american": odds_american,
        "bookmaker": bookmaker, "source": "espn_public_data",
        "source_record_id": source_id[:180], "snapshot_type": "update",
        "observed_at": observed_at,
    }

def scoreboard(sport: str, date_value: str | None = None) -> dict:
    """Fetch a modest free scoreboard where a documented public endpoint exists."""
    checked_at = datetime.now(timezone.utc).isoformat()
    if sport == "baseball":
        day = date_value or datetime.now(timezone.utc).date().isoformat()
        params = urlencode({"sportId": 1, "date": day, "hydrate": "team,linescore"})
        url = f"https://statsapi.mlb.com/api/v1/schedule?{params}"
        provider = "mlb_stats_api"
    elif sport in {"soccer", "basketball", "cricket", "tennis"}:
        params = urlencode({"sport": "football" if sport == "soccer" else sport, "limit": 50})
        url = f"https://sportscore.com/api/widget/matches/?{params}"
        provider = "sportscore"
    else:
        raise ValueError("Free live scoreboard is not yet wired for this sport.")

    payload = _get_json(url)
    return {
        "sport": sport,
        "provider": provider,
        "checked_at": checked_at,
        "source_url": url,
        "attribution_required": provider == "sportscore",
        "data": payload,
        "note": "Raw provider response is returned with source and retrieval time. Confirm event status and timestamps before using it for betting decisions.",
    }



def _get_csv_rows(url: str, timeout: float = 20.0) -> list[dict]:
    """Fetch a CSV release and return rows as dictionaries."""
    request = Request(url, headers={"User-Agent": "EdgewisePicks/0.1 (sports data research)"})
    try:
        with urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise ProviderError(f"Provider returned HTTP {response.status}.")
            content = response.read().decode("utf-8-sig")
        return list(DictReader(StringIO(content)))
    except HTTPError as exc:
        raise ProviderError(f"Provider returned HTTP {exc.code}.") from exc
    except (URLError, TimeoutError, UnicodeDecodeError) as exc:
        raise ProviderError("Provider CSV could not be reached or decoded.") from exc


def nflverse_data(resource: str, season: int | None = None) -> dict:
    """Fetch free NFL season, schedule, stat, injury and depth-chart CSV releases."""
    resource_paths = {
        "schedules": "https://github.com/nflverse/nflverse-data/releases/download/schedules/games.csv",
        "player_stats": f"https://github.com/nflverse/nflverse-data/releases/download/stats_player/stats_player_week_{season}.csv",
        "play_by_play": f"https://github.com/nflverse/nflverse-data/releases/download/pbp/play_by_play_{season}.csv",
        "snap_counts": f"https://github.com/nflverse/nflverse-data/releases/download/snap_counts/snap_counts_{season}.csv",
        "team_stats": f"https://github.com/nflverse/nflverse-data/releases/download/stats_team/stats_team_week_{season}.csv",
        "injuries": f"https://github.com/nflverse/nflverse-data/releases/download/injuries/injuries_{season}.csv",
        "depth_charts": f"https://github.com/nflverse/nflverse-data/releases/download/depth_charts/depth_charts_{season}.csv",
        "rosters": f"https://github.com/nflverse/nflverse-data/releases/download/rosters/roster_{season}.csv",
    }
    if resource not in resource_paths:
        raise ValueError("NFL resource must be schedules, player_stats, play_by_play, snap_counts, team_stats, injuries, depth_charts, or rosters.")
    if resource != "schedules" and (season is None or season < 2001 or season > 2100):
        raise ValueError("A valid season is required for this NFL resource.")
    url = resource_paths[resource]
    rows = _get_csv_rows(url)
    return {
        "provider": "nflverse", "sport": "nfl", "resource": resource,
        "season": season, "checked_at": datetime.now(timezone.utc).isoformat(),
        "source_url": url, "row_count": len(rows), "data": rows,
        "attribution_required": True,
        "note": "Free community-maintained NFL dataset. Check row timestamps and source update schedule; not a live sportsbook odds feed.",
    }



def normalize_nfl_rows(resource: str, rows: list[dict], observed_at: str | None = None) -> list[dict]:
    """Normalize NFL schedule, player stats, injuries and depth-chart CSV rows."""
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    output = []
    play_opportunity_counts = {}
    play_by_play_games = {}
    for row_index, row in enumerate(rows):
        season = row.get("season") or ""
        week = row.get("week") or ""
        game_id = row.get("game_id") or ""
        if resource == "schedules":
            game_id = str(game_id or f"{season}:{week}:{row.get('away_team')}:{row.get('home_team')}")
            event_key = f"nfl:{game_id}"
            start = row.get("game_date") or row.get("gameday")
            try:
                event_start = datetime.fromisoformat(str(start).replace("Z", "+00:00")) if start else None
                if event_start is not None and event_start.tzinfo is None:
                    event_start = event_start.replace(tzinfo=timezone.utc)
            except ValueError:
                event_start = None
            status = "final" if row.get("home_score") not in (None, "") and row.get("away_score") not in (None, "") else "scheduled"
            schedule_context = {
                "season": season, "week": week, "gameday": start,
                "season_type": row.get("season_type"), "game_type": row.get("game_type"),
                "stadium": row.get("stadium"), "location": row.get("location"),
                "roof": row.get("roof"), "surface": row.get("surface"),
                "temperature_f": row.get("temp"), "wind_mph": row.get("wind"),
                "divisional_game": row.get("div_game"),
            }
            output.append({
                "sport": "nfl", "league": "NFL", "event_key": event_key,
                "event_start_at": event_start, "entity_type": "event", "entity_id": game_id,
                "entity_name": f"{row.get('away_team', '')} at {row.get('home_team', '')}",
                "metric": "game_status", "value_number": None, "value_text": status,
                "unit": "", "source": "nflverse", "source_record_id": f"{event_key}:status",
                "observed_at": timestamp, "context": schedule_context,
            })
            for field, unit in (("roof", ""), ("surface", ""), ("stadium", ""), ("location", ""),
                                ("season_type", ""), ("game_type", ""), ("div_game", "")):
                value = row.get(field)
                if value not in (None, ""):
                    output.append({
                        "sport": "nfl", "league": "NFL", "event_key": event_key,
                        "event_start_at": event_start, "entity_type": "event", "entity_id": game_id,
                        "entity_name": f"{row.get('away_team', '')} at {row.get('home_team', '')}",
                        "metric": f"game_{field}", "value_number": None, "value_text": str(value),
                        "unit": unit, "source": "nflverse", "source_record_id": f"{event_key}:game_{field}",
                        "observed_at": timestamp, "context": schedule_context,
                    })
            for field, unit in (("temp", "°F"), ("wind", "mph")):
                raw_value = row.get(field)
                if raw_value not in (None, ""):
                    try:
                        numeric_value = float(raw_value)
                    except (TypeError, ValueError):
                        continue
                    if math.isfinite(numeric_value):
                        output.append({
                            "sport": "nfl", "league": "NFL", "event_key": event_key,
                            "event_start_at": event_start, "entity_type": "event", "entity_id": game_id,
                            "entity_name": f"{row.get('away_team', '')} at {row.get('home_team', '')}",
                            "metric": "game_temperature" if field == "temp" else "game_wind",
                            "value_number": numeric_value, "value_text": None, "unit": unit,
                            "source": "nflverse", "source_record_id": f"{event_key}:game_{field}",
                            "observed_at": timestamp, "context": schedule_context,
                        })
            for side in ("away", "home"):
                team = row.get(f"{side}_team")
                score = row.get(f"{side}_score")
                if team and score not in (None, ""):
                    try:
                        numeric_score = float(score)
                    except (TypeError, ValueError):
                        continue
                    output.append({
                        "sport": "nfl", "league": "NFL", "event_key": event_key,
                        "event_start_at": event_start, "entity_type": "team", "entity_id": str(team),
                        "entity_name": str(team), "metric": f"{side}_score",
                        "value_number": numeric_score, "value_text": None, "unit": "points",
                        "source": "nflverse", "source_record_id": f"{event_key}:{side}_score",
                        "observed_at": timestamp, "context": {**schedule_context, "team": str(team),
                            "opponent_team": str(row.get("home_team" if side == "away" else "away_team") or ""),
                            "home_away": side},
                    })
            continue
        if resource == "play_by_play":
            # Aggregate play-level opportunity counts into one player/game row.
            # Red-zone is the opponent's 20-yard line or closer; inside-five is <= 5.
            try:
                yardline = float(row.get("yardline_100"))
                if not math.isfinite(yardline) or not 0 <= yardline <= 100:
                    yardline = None
            except (TypeError, ValueError):
                yardline = None
            goal_to_go = str(row.get("goal_to_go") or "").strip().casefold() in {"1", "1.0", "true", "yes"}
            game_key = str(game_id or "")
            if not game_key:
                continue
            event_key = f"nfl:{game_key}"
            coverage = play_by_play_games.setdefault(game_key, {
                "event_start_at": None, "season": season, "week": week,
                "rows_seen": 0, "rows_with_game_date": 0,
                "rows_missing_game_date": 0, "game_dates_seen": set(),
                "home_team": row.get("home_team"), "away_team": row.get("away_team"),
            })
            coverage["rows_seen"] += 1
            # nflverse PBP includes game_date. Preserve it on player/game
            # opportunity rows so walk-forward research can apply kickoff cutoffs.
            raw_game_date = row.get("game_date") or row.get("gameday")
            try:
                event_start = datetime.fromisoformat(str(raw_game_date).replace("Z", "+00:00")) if raw_game_date else None
                if event_start is not None and event_start.tzinfo is None:
                    event_start = event_start.replace(tzinfo=timezone.utc)
            except ValueError:
                event_start = None
            if event_start is not None:
                coverage["event_start_at"] = event_start
                coverage["rows_with_game_date"] += 1
                coverage["game_dates_seen"].add(event_start.date().isoformat())
            else:
                coverage["rows_missing_game_date"] += 1
            opportunities = []
            if str(row.get("pass_attempt") or "").strip().casefold() in {"1", "1.0", "true", "yes"}:
                receiver_id = str(row.get("receiver_player_id") or "").strip()
                if receiver_id:
                    opportunities.append((receiver_id, str(row.get("receiver_player_name") or receiver_id),
                        "target", "red_zone_targets" if yardline is not None and yardline <= 20 else None,
                        "inside_5_targets" if yardline is not None and yardline <= 5 else None,
                        "goal_to_go_targets" if goal_to_go else None))
            if str(row.get("rush_attempt") or "").strip().casefold() in {"1", "1.0", "true", "yes"}:
                rusher_id = str(row.get("rusher_player_id") or "").strip()
                if rusher_id:
                    opportunities.append((rusher_id, str(row.get("rusher_player_name") or rusher_id),
                        "carry", "red_zone_carries" if yardline is not None and yardline <= 20 else None,
                        "inside_5_carries" if yardline is not None and yardline <= 5 else None,
                        "goal_to_go_carries" if goal_to_go else None))
            for pid, pname, kind, red_metric, five_metric, goal_metric in opportunities:
                key = (game_key, pid)
                record = play_opportunity_counts.setdefault(key, {
                    "player_id": pid, "player_name": pname, "game_id": game_key,
                    "event_start_at": event_start,
                    "season": season, "week": week, "team": row.get("posteam"),
                    "opponent_team": row.get("defteam"),
                    "red_zone_targets": 0, "red_zone_carries": 0,
                    "inside_5_targets": 0, "inside_5_carries": 0,
                    "goal_to_go_targets": 0, "goal_to_go_carries": 0,
                })
                # A player's first observed play may lack game_date even when
                # later rows carry it. Backfill rather than freezing a null kickoff.
                if record["event_start_at"] is None and event_start is not None:
                    record["event_start_at"] = event_start
                if red_metric:
                    record[red_metric] += 1
                if five_metric:
                    record[five_metric] += 1
                if goal_metric:
                    record[goal_metric] += 1
            continue
        player_id = str(row.get("gsis_id") or row.get("player_id") or row.get("pfr_id") or row.get("pfr_player_id") or row.get("full_name") or row.get("player_name") or f"row-{row_index}")
        player_name = str(row.get("full_name") or row.get("player_name") or row.get("player_display_name") or row.get("player") or "")
        team = row.get("team") or row.get("recent_team") or ""
        base_context = {
            "season": season, "week": week, "team": team,
            "opponent_team": row.get("opponent_team") or row.get("opp") or row.get("opponent"),
            "opponent_team_id": row.get("opponent_team") or row.get("opp") or row.get("opponent"),
            "home_away": row.get("home_away") or row.get("game_location"),
            "position": row.get("position"),
            "game_id": str(game_id) if game_id else None,
        }
        if resource == "rosters":
            for field in ("position", "status", "jersey_number", "team"):
                value = row.get(field)
                if value not in (None, ""):
                    output.append({
                        "sport": "nfl", "league": "NFL", "event_key": "",
                        "event_start_at": None, "entity_type": "player", "entity_id": player_id,
                        "entity_name": player_name, "metric": f"roster_{field}",
                        "value_number": None, "value_text": str(value), "unit": "",
                        "source": "nflverse", "source_record_id": f"{player_id}:{season}:{field}",
                        "observed_at": timestamp, "context": base_context,
                    })
        elif resource == "injuries":
            for field in ("report_status", "practice_status", "game_status", "injury_type", "body_part"):
                value = row.get(field)
                if value not in (None, ""):
                    output.append({
                        "sport": "nfl", "league": "NFL", "event_key": "",
                        "event_start_at": None, "entity_type": "player", "entity_id": player_id,
                        "entity_name": player_name, "metric": "injury_status" if field in {"report_status", "game_status"} else field,
                        "value_number": None, "value_text": str(value), "unit": "",
                        "source": "nflverse", "source_record_id": f"{player_id}:{season}:{week}:{field}",
                        "observed_at": timestamp, "context": base_context,
                    })
        elif resource == "depth_charts":
            depth = row.get("depth_position") or row.get("depth_team") or row.get("depth")
            if depth not in (None, ""):
                output.append({
                    "sport": "nfl", "league": "NFL", "event_key": f"nfl:{game_id}" if game_id else "",
                    "event_start_at": None, "entity_type": "player", "entity_id": player_id,
                    "entity_name": player_name, "metric": "depth_chart_position",
                    "value_number": None, "value_text": str(depth), "unit": "",
                    "source": "nflverse", "source_record_id": f"{player_id}:{season}:{week}:depth",
                    "observed_at": timestamp, "context": base_context,
                })
        elif resource == "team_stats":
            team_id = str(row.get("team") or row.get("recent_team") or "")
            if not team_id:
                continue
            excluded = {"season", "week", "team", "recent_team", "opponent_team", "game_id", "season_type"}
            for metric, raw in row.items():
                if metric in excluded or raw in (None, ""):
                    continue
                try:
                    number = float(raw)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(number):
                    continue
                output.append({
                    "sport": "nfl", "league": "NFL", "event_key": f"nfl:{game_id}" if game_id else "",
                    "event_start_at": None, "entity_type": "team", "entity_id": team_id,
                    "entity_name": team_id, "metric": metric,
                    "value_number": number, "value_text": None, "unit": "",
                    "source": "nflverse", "source_record_id": f"{team_id}:{season}:{week}:{metric}",
                    "observed_at": timestamp, "context": {
                        **base_context, "stat_scope": "game" if game_id else "unknown",
                        "game_id": str(game_id) if game_id else None,
                    },
                })
        elif resource in {"player_stats", "snap_counts"}:
            snap_metrics = {
                "offense_snaps": "offense_snaps", "offense_pct": "snap_pct",
                "defense_snaps": "defense_snaps", "defense_pct": "defense_snap_pct",
                "st_snaps": "special_teams_snaps", "st_pct": "special_teams_snap_pct",
            }
            excluded = {"season", "week", "player_id", "gsis_id", "pfr_id", "pfr_player_id",
                        "team", "recent_team", "position", "player_name", "player_display_name",
                        "full_name", "player", "opponent_team", "opp", "opponent", "game_id",
                        "season_type", "player_jersey_number"}
            if resource == "snap_counts":
                excluded.update(set(row) - set(snap_metrics))
            for metric, raw in row.items():
                if metric in excluded or raw in (None, ""):
                    continue
                try:
                    number = float(raw)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(number):
                    continue
                if resource == "snap_counts" and metric.endswith("_pct") and 0 <= number <= 1:
                    number *= 100
                output.append({
                    "sport": "nfl", "league": "NFL",
                    "event_key": f"nfl:{game_id}" if game_id else "",
                    "event_start_at": None, "entity_type": "player", "entity_id": player_id,
                    "entity_name": player_name,
                    "metric": snap_metrics.get(metric, metric) if resource == "snap_counts" else metric,
                    "value_number": number, "value_text": None,
                    "unit": "percent" if metric.endswith("_pct") else "snaps" if metric.endswith("_snaps") else "",
                    "source": "nflverse",
                    "source_record_id": f"{player_id}:{f'nfl:{game_id}' if game_id else season}:{week}:{metric}",
                    "observed_at": timestamp,
                    "context": {**base_context, "stat_scope": "game" if game_id else "unknown", "game_id": str(game_id) if game_id else None},
                })
    # Explicit game-level evidence that PBP rows were received.
    for game_id, coverage in play_by_play_games.items():
        event_key = f"nfl:{game_id}"
        output.append({
            "sport": "nfl", "league": "NFL", "event_key": event_key,
            "event_start_at": coverage["event_start_at"], "entity_type": "event",
            "entity_id": game_id,
            "entity_name": f"{coverage.get('away_team') or ''} at {coverage.get('home_team') or ''}",
            "metric": "play_by_play_coverage", "value_number": 1.0, "value_text": None,
            "unit": "covered_game", "source": "nflverse",
            "source_record_id": f"{event_key}:play_by_play_coverage",
            "observed_at": timestamp,
            "context": {"season": coverage["season"], "week": coverage["week"],
                "game_id": game_id, "stat_scope": "game",
                "source_rows_seen": coverage["rows_seen"],
                "rows_with_game_date": coverage["rows_with_game_date"],
                "rows_missing_game_date": coverage["rows_missing_game_date"],
                "game_dates_seen": sorted(coverage["game_dates_seen"]),
                "coverage_semantics": "PBP rows received; date counters describe row metadata quality, not complete game coverage or a player participation list."},
        })
    for record in play_opportunity_counts.values():
        event_key = f"nfl:{record['game_id']}"
        for metric in ("red_zone_targets", "red_zone_carries", "inside_5_targets",
                       "inside_5_carries", "goal_to_go_targets", "goal_to_go_carries"):
            output.append({
                "sport": "nfl", "league": "NFL", "event_key": event_key,
                "event_start_at": record["event_start_at"], "entity_type": "player",
                "entity_id": record["player_id"], "entity_name": record["player_name"],
                "metric": metric, "value_number": record[metric], "value_text": None,
                "unit": "opportunities", "source": "nflverse",
                "source_record_id": f"{record['player_id']}:{event_key}:{metric}",
                "observed_at": timestamp,
                "context": {"season": record["season"], "week": record["week"],
                    "team": record["team"], "opponent_team": record["opponent_team"],
                    "opponent_team_id": record["opponent_team"], "game_id": record["game_id"],
                    "stat_scope": "game", "opportunity_source": "nflverse_play_by_play"},
            })
    return output


def normalize_nhl_scoreboard(payload: dict, observed_at: str | None = None) -> list[dict]:
    """Normalize NHL event states and home/away scores into observations."""
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    rows = []
    for game in payload.get("games", []):
        game_id = game.get("id")
        if game_id is None:
            continue
        event_key = f"nhl:{game_id}"
        start = game.get("startTimeUTC")
        state = game.get("gameState") or game.get("gameScheduleState") or ""
        rows.append({
            "sport": "nhl", "league": "NHL", "event_key": event_key,
            "event_start_at": start, "entity_type": "event", "entity_id": str(game_id),
            "entity_name": f"{(game.get('awayTeam') or {}).get('name', {}).get('default', '')} at {(game.get('homeTeam') or {}).get('name', {}).get('default', '')}",
            "metric": "game_status", "value_number": None, "value_text": str(state),
            "unit": "", "source": "nhl_web_api", "source_record_id": f"{event_key}:status",
            "observed_at": timestamp, "context": {"game_date": payload.get("currentDate")},
        })
        for side in ("away", "home"):
            team = game.get(f"{side}Team") or {}
            score = team.get("score")
            abbrev = team.get("abbrev")
            if score is None or not abbrev:
                continue
            rows.append({
                "sport": "nhl", "league": "NHL", "event_key": event_key,
                "event_start_at": start, "entity_type": "team", "entity_id": str(abbrev),
                "entity_name": (team.get("name") or {}).get("default", str(abbrev)),
                "metric": f"{side}_score", "value_number": float(score),
                "value_text": None, "unit": "goals", "source": "nhl_web_api",
                "source_record_id": f"{event_key}:{side}_score", "observed_at": timestamp,
                "context": {"side": side, "game_status": state},
            })
    return rows



def normalize_ncaab_stats(payload: dict, stat_path: str, season: int, observed_at: str | None = None) -> list[dict]:
    """Normalize NCAA team or individual statistical leaderboard rows."""
    if not re.fullmatch(r"(individual|team)/\d{1,3}", stat_path):
        raise ValueError("NCAA stats require an individual or team category path.")
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    rows = payload if isinstance(payload, list) else None
    if rows is None:
        for key in ("data", "stats", "leaders", "results", "teams", "players"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                rows = candidate
                break
    if rows is None:
        rows = []
    entity_type = "player" if stat_path.startswith("individual/") else "team"
    output = []
    id_fields = ("playerId", "player_id", "teamId", "team_id", "schoolId", "school_id", "id")
    name_fields = ("playerName", "player_name", "player", "teamName", "team_name", "team", "school", "name")
    metadata_fields = {
        "rank", "rankDisplay", "jersey", "jerseyNumber", "conference", "conferenceName",
        "logo", "url", "position", "team", "teamName", "school", "schoolName",
        "gamesPlayed", "games_played", "playerImage", "headshot",
    }
    excluded = set(id_fields) | set(name_fields) | metadata_fields
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        entity_id = next((row.get(key) for key in id_fields if row.get(key) not in (None, "")), None)
        entity_name = next((row.get(key) for key in name_fields if row.get(key) not in (None, "")), None)
        if isinstance(entity_name, dict):
            entity_name = entity_name.get("full") or entity_name.get("default") or str(entity_name)
        entity_id = str(entity_id or entity_name or f"{stat_path}:{index}")
        entity_name = str(entity_name or entity_id)
        metrics = []
        stat_name = row.get("statName") or row.get("stat_name") or row.get("category")
        stat_value = row.get("statValue") if row.get("statValue") is not None else row.get("value")
        if stat_name and stat_value not in (None, ""):
            metrics.append((str(stat_name), stat_value))
        else:
            metrics.extend((key, value) for key, value in row.items() if key not in excluded and value not in (None, ""))
        for metric, raw in metrics:
            if isinstance(raw, (dict, list, bool)):
                continue
            raw_text = str(raw).strip()
            unit = "%" if raw_text.endswith("%") else ""
            numeric_text = raw_text[:-1].strip() if unit else raw_text
            try:
                number = float(numeric_text.replace(",", ""))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(number):
                continue
            metric_key = re.sub(r"[^a-z0-9_]+", "_", metric.lower()).strip("_")[:120]
            if not metric_key:
                continue
            output.append({
                "sport": "ncaab", "league": "NCAA Men's Division I", "event_key": "",
                "event_start_at": None, "entity_type": entity_type, "entity_id": entity_id,
                "entity_name": entity_name, "metric": metric_key, "value_number": number,
                "value_text": None, "unit": unit, "source": "ncaa_api",
                "source_record_id": f"{season}:{stat_path}:{entity_id}:{metric_key}",
                "observed_at": timestamp,
                "context": {
                    "season": season,
                    "stat_path": stat_path,
                    "rank": row.get("rank") or row.get("rankDisplay"),
                    "conference": row.get("conferenceName") or row.get("conference"),
                    "team": row.get("teamName") or row.get("team") or row.get("schoolName") or row.get("school"),
                    "position": row.get("position"),
                    "games_played": row.get("gamesPlayed") or row.get("games_played"),
                    "source_stat_label": str(stat_name) if stat_name else metric,
                },
            })
    return output

def normalize_nhl_roster(payload: dict, team: str, observed_at: str | None = None) -> list[dict]:
    """Normalize NHL team roster membership so player IDs can be discovered before stat refresh."""
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    output = []
    for group in ("forwards", "defensemen", "goalies"):
        for player in payload.get(group, []) if isinstance(payload, dict) else []:
            if not isinstance(player, dict):
                continue
            player_id = player.get("id") or player.get("playerId")
            if player_id is None:
                continue
            first = player.get("firstName") or {}
            last = player.get("lastName") or {}
            if isinstance(first, dict):
                first = first.get("default") or ""
            if isinstance(last, dict):
                last = last.get("default") or ""
            name = str(player.get("fullName") or f"{first} {last}".strip() or player_id)
            position = player.get("positionCode") or {"forwards": "F", "defensemen": "D", "goalies": "G"}[group]
            base = {
                "sport": "nhl", "league": "NHL", "event_key": "",
                "event_start_at": None, "entity_type": "player",
                "entity_id": str(player_id), "entity_name": name,
                "unit": "", "source": "nhl_web_api",
                "observed_at": timestamp,
                "context": {"team": team.upper(), "position": position, "roster_group": group},
            }
            for metric, value in (
                ("roster_status", "current_roster"),
                ("position", str(position)),
                ("team", team.upper()),
            ):
                output.append({
                    **base, "metric": metric,
                    "value_number": None, "value_text": value,
                    "source_record_id": f"nhl:roster:{team.upper()}:{player_id}:{metric}",
                })
    return output


def normalize_nhl_boxscore(payload: dict, game_id: int, observed_at: str | None = None,
                           event_key_override: str | None = None,
                           game_context: dict | None = None) -> list[dict]:
    """Normalize NHL per-game skater and goalie box-score stats for safe prop settlement."""
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    event_key = event_key_override or f"nhl:{game_id}"
    player_stats = payload.get("playerByGameStats") or {}
    game_context = game_context or {}
    team_context = {}
    for side in ("awayTeam", "homeTeam"):
        team = game_context.get(side) or {}
        opponent_side = "homeTeam" if side == "awayTeam" else "awayTeam"
        opponent = game_context.get(opponent_side) or {}
        team_name_value = team.get("name") or team.get("placeName") or {}
        opponent_name_value = opponent.get("name") or opponent.get("placeName") or {}
        if isinstance(team_name_value, dict):
            team_name_value = team_name_value.get("default") or ""
        if isinstance(opponent_name_value, dict):
            opponent_name_value = opponent_name_value.get("default") or ""
        team_context[side] = {
            "team": team.get("abbrev") or team.get("teamAbbrev"),
            "opponent_team": opponent_name_value or opponent.get("abbrev"),
            "opponent_team_id": opponent.get("abbrev") or opponent.get("teamAbbrev"),
            "home_away": "away" if side == "awayTeam" else "home",
            "team_name": team_name_value or team.get("abbrev"),
        }
    rows = []
    for side in ("awayTeam", "homeTeam"):
        team_stats = player_stats.get(side) or {}
        for group in ("forwards", "defense", "defensemen", "goalies"):
            players = team_stats.get(group) or []
            for player in players:
                if not isinstance(player, dict):
                    continue
                player_id = player.get("playerId") or player.get("id")
                if player_id is None:
                    continue
                raw_name = player.get("name") or player.get("playerName") or ""
                if isinstance(raw_name, dict):
                    raw_name = raw_name.get("default") or raw_name.get("full") or ""
                name = str(raw_name).strip()
                for metric, raw in player.items():
                    if metric in {"playerId", "id", "name", "playerName", "position", "sweaterNumber"}:
                        continue
                    if isinstance(raw, bool) or raw in (None, ""):
                        continue
                    try:
                        number = float(raw)
                    except (TypeError, ValueError):
                        continue
                    if not math.isfinite(number):
                        continue
                    rows.append({
                        "sport": "nhl", "league": "NHL", "event_key": event_key,
                        "event_start_at": payload.get("startTimeUTC"),
                        "entity_type": "player", "entity_id": str(player_id),
                        "entity_name": name or str(player_id), "metric": str(metric).casefold(),
                        "value_number": number, "value_text": None, "unit": "",
                        "source": "nhl_web_api",
                        "source_record_id": f"{event_key}:{player_id}:{metric}",
                        "observed_at": timestamp,
                        "context": {"stat_scope": "game", "game_id": str(game_id),
                                    "team_side": side, "player_group": group,
                                    **team_context.get(side, {})},
                    })
    return rows


def normalize_nhl_player_landing(payload: dict, player_id: int, observed_at: str | None = None) -> list[dict]:
    """Flatten numeric NHL player landing stats while preserving their source path."""
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    first = payload.get("firstName") or {}
    last = payload.get("lastName") or {}
    if isinstance(first, dict):
        first = first.get("default") or ""
    if isinstance(last, dict):
        last = last.get("default") or ""
    name = str(payload.get("fullName") or payload.get("name") or f"{first} {last}".strip() or player_id)
    team = payload.get("currentTeamAbbrev") or payload.get("teamAbbrev") or ""
    position = payload.get("position") or ""
    excluded = {"playerId", "id", "firstName", "lastName", "fullName", "name", "headshot",
                "currentTeamAbbrev", "teamAbbrev", "position", "birthDate", "birthCity",
                "birthCountry", "shootsCatches", "height", "weight", "draftDetails"}
    rows = []

    def walk(value, path):
        if isinstance(value, dict):
            for key, child in value.items():
                if not path and key in excluded:
                    continue
                walk(child, path + [str(key)])
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, path + [str(index)])
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value)
            if not math.isfinite(number):
                return
            metric = re.sub(r"[^a-z0-9_]+", "_", "_".join(path).lower()).strip("_")[:120]
            if not metric:
                return
            rows.append({
                "sport": "nhl", "league": "NHL", "event_key": "",
                "event_start_at": None, "entity_type": "player",
                "entity_id": str(player_id), "entity_name": name,
                "metric": metric, "value_number": number, "value_text": None,
                "unit": "", "source": "nhl_web_api",
                "source_record_id": f"player:{player_id}:{metric}",
                "observed_at": timestamp,
                "context": {"team": team, "position": position, "stats_path": ".".join(path)},
            })

    for section in ("featuredStats", "stats", "seasonTotals"):
        if section in payload:
            walk(payload[section], [section])
    return rows


def normalize_nhl_leaders(payload: dict, resource: str, observed_at: str | None = None) -> list[dict]:
    """Normalize NHL skater or goalie leader tables into player-stat observations."""
    if resource not in {"skater_leaders", "goalie_leaders"}:
        raise ValueError("NHL leader resource must be skater_leaders or goalie_leaders.")
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    candidates = payload if isinstance(payload, list) else None
    if candidates is None:
        for key in ("data", "skaters", "goalies", "leaders", "stats"):
            value = payload.get(key)
            if isinstance(value, list):
                candidates = value
                break
    if candidates is None:
        candidates = []
    excluded = {"playerId", "id", "teamAbbrev", "team", "firstName", "lastName", "name", "headshot", "position", "playerSlug"}
    rows = []
    for player in candidates:
        if not isinstance(player, dict):
            continue
        player_id = player.get("playerId") or player.get("id")
        if player_id is None:
            continue
        first = player.get("firstName") or {}
        last = player.get("lastName") or {}
        if isinstance(first, dict):
            first = first.get("default") or ""
        if isinstance(last, dict):
            last = last.get("default") or ""
        name = str(player.get("name") or f"{first} {last}".strip() or player_id)
        team = player.get("teamAbbrev") or player.get("team") or ""
        for metric, raw in player.items():
            if metric in excluded or raw in (None, ""):
                continue
            if isinstance(raw, bool) or isinstance(raw, (dict, list)):
                continue
            try:
                number = float(raw)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(number):
                continue
            rows.append({
                "sport": "nhl", "league": "NHL", "event_key": "",
                "event_start_at": None, "entity_type": "player", "entity_id": str(player_id),
                "entity_name": name, "metric": metric.lower(), "value_number": number,
                "value_text": None, "unit": "", "source": "nhl_web_api",
                "source_record_id": f"{resource}:{player_id}:{metric}",
                "observed_at": timestamp,
                "context": {"team": team, "resource": resource},
            })
    return rows


def espn_ncaab_event_summary(event_id: str) -> dict:
    """Fetch one ESPN men's college basketball event summary/box score."""
    if not str(event_id).isdigit():
        raise ValueError("ESPN event id must contain digits only.")
    url = f"https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/summary?event={event_id}"
    payload = _get_json(url)
    return {
        "provider": "espn_public_data", "sport": "ncaab", "event_id": str(event_id),
        "checked_at": datetime.now(timezone.utc).isoformat(), "source_url": url,
        "attribution_required": True, "data": payload,
        "note": "Undocumented public ESPN event summary. Player box-score availability and reuse rights are not guaranteed.",
    }


def normalize_espn_ncaab_boxscore(payload: dict, event_id: str,
                                   observed_at: str | None = None) -> list[dict]:
    """Normalize ESPN college basketball player box-score rows as game-scoped observations."""
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    event_key = f"espn:ncaab:mens-college-basketball:{event_id}"
    boxscore = payload.get("boxscore") or {}
    header = payload.get("header") or {}
    competition = (header.get("competitions") or [{}])[0] if isinstance(header, dict) else {}
    competitors = competition.get("competitors") or [] if isinstance(competition, dict) else []
    competitor_context = {}
    for competitor in competitors:
        if not isinstance(competitor, dict):
            continue
        competitor_team = competitor.get("team") or {}
        competitor_id = str(competitor.get("id") or competitor_team.get("id") or "")
        if not competitor_id:
            continue
        opponent = next((
            item for item in competitors
            if isinstance(item, dict)
            and str(item.get("id") or (item.get("team") or {}).get("id") or "") != competitor_id
        ), None)
        opponent_team = (opponent or {}).get("team") or {}
        competitor_context[competitor_id] = {
            "home_away": competitor.get("homeAway"),
            "opponent_team_id": str((opponent or {}).get("id") or opponent_team.get("id") or "") or None,
            "opponent_team": str(opponent_team.get("displayName") or opponent_team.get("name") or (opponent or {}).get("displayName") or "") or None,
        }
    output = []
    for team_block in boxscore.get("players", []) if isinstance(boxscore, dict) else []:
        if not isinstance(team_block, dict):
            continue
        team = team_block.get("team") or {}
        team_id = str(team.get("id") or team.get("abbreviation") or team.get("displayName") or "")
        team_name = str(team.get("displayName") or team.get("name") or team_id)
        team_context = competitor_context.get(team_id, {})
        player_context = {
            "stat_scope": "game", "game_id": str(event_id),
            "team_id": team_id, "team": team_name,
            "home_away": team_context.get("home_away"),
            "opponent_team_id": team_context.get("opponent_team_id"),
            "opponent_team": team_context.get("opponent_team"),
        }
        for group in team_block.get("statistics", []) or []:
            if not isinstance(group, dict):
                continue
            keys = group.get("keys") or group.get("labels") or []
            labels = group.get("labels") or keys
            for athlete_row in group.get("athletes", []) or []:
                if not isinstance(athlete_row, dict):
                    continue
                athlete = athlete_row.get("athlete") or {}
                player_id = athlete.get("id") or athlete_row.get("id")
                if player_id is None:
                    continue
                player_name = athlete.get("displayName") or athlete.get("fullName") or athlete.get("shortName") or str(player_id)
                raw_stats = athlete_row.get("stats") or athlete_row.get("statistics") or []
                if isinstance(raw_stats, dict):
                    pairs = list(raw_stats.items())
                elif isinstance(raw_stats, list):
                    pairs = []
                    for index, raw in enumerate(raw_stats):
                        key = str(keys[index]) if index < len(keys) else ""
                        label = str(labels[index]) if index < len(labels) else key
                        pairs.append((key or label, raw))
                else:
                    continue
                for raw_key, raw_value in pairs:
                    if raw_value in (None, "", "--", "-", "—") or isinstance(raw_value, (dict, list, bool)):
                        continue
                    key = str(raw_key or "").strip()
                    metric = re.sub(r"[^a-z0-9]+", "_", key.casefold()).strip("_")[:100]
                    if not metric:
                        continue
                    text_value = str(raw_value).strip()
                    if re.fullmatch(r"\d{1,3}-\d{1,3}", text_value) and key.casefold() in {"fg", "3pt", "ft"}:
                        made, attempted = (int(part) for part in text_value.split("-", 1))
                        for suffix, split_value in (("made", made), ("attempts", attempted)):
                            split_metric = f"{metric}_{suffix}"
                            output.append({
                                "sport": "ncaab", "league": "NCAA Men's Division I",
                                "event_key": event_key, "event_start_at": payload.get("header", {}).get("competitions", [{}])[0].get("date") if isinstance(payload.get("header"), dict) else None,
                                "entity_type": "player", "entity_id": str(player_id),
                                "entity_name": str(player_name), "metric": split_metric,
                                "value_number": float(split_value), "value_text": None, "unit": "attempts",
                                "source": "espn_public_data",
                                "source_record_id": f"{event_key}:{player_id}:{split_metric}:{timestamp}"[:180],
                                "observed_at": timestamp,
                                "context": {**player_context,
                                            "stat_group": group.get("name") or group.get("displayName")},
                            })
                        continue
                    unit = "%" if text_value.endswith("%") else ""
                    numeric_text = text_value[:-1].strip() if unit else text_value
                    if re.fullmatch(r"\d{1,2}:\d{2}", numeric_text):
                        minutes, seconds = numeric_text.split(":")
                        number = int(minutes) + int(seconds) / 60
                        unit = "minutes"
                    else:
                        try:
                            number = float(numeric_text.replace(",", ""))
                        except (TypeError, ValueError):
                            continue
                    if not math.isfinite(number):
                        continue
                    output.append({
                        "sport": "ncaab", "league": "NCAA Men's Division I",
                        "event_key": event_key, "event_start_at": payload.get("header", {}).get("competitions", [{}])[0].get("date") if isinstance(payload.get("header"), dict) else None,
                        "entity_type": "player", "entity_id": str(player_id),
                        "entity_name": str(player_name), "metric": metric,
                        "value_number": number, "value_text": None, "unit": unit,
                        "source": "espn_public_data",
                        "source_record_id": f"{event_key}:{player_id}:{metric}:{timestamp}"[:180],
                        "observed_at": timestamp,
                        "context": {**player_context,
                                    "stat_group": group.get("name") or group.get("displayName")},
                    })
    return output


def ncaa_basketball_data(resource: str, date_value: str | None = None, season: int | None = None, game_id: int | None = None, stat_path: str | None = None) -> dict:
    """Fetch NCAA men's Division I basketball scores, schedules or rankings."""
    base = "https://ncaa-api.henrygd.me"
    if resource == "scoreboard":
        day = datetime.strptime(date_value, "%Y-%m-%d") if date_value else datetime.now(timezone.utc)
        path = f"/scoreboard/basketball-men/d1/{day:%Y/%m/%d}/all-conf"
    elif resource == "schedule":
        year = season or (datetime.strptime(date_value, "%Y-%m-%d").year if date_value else datetime.now(timezone.utc).year)
        path = f"/schedule-alt/basketball-men/d1/{year}"
    elif resource == "rankings":
        path = "/rankings/basketball-men/d1/associated-press"
    elif resource == "schools":
        path = "/schools-index"
    elif resource in {"boxscore", "play_by_play", "team_stats"}:
        if not game_id:
            raise ValueError("An NCAA game id is required for game details.")
        suffix = {"boxscore": "boxscore", "play_by_play": "play-by-play", "team_stats": "team-stats"}[resource]
        path = f"/game/{game_id}/{suffix}"
    elif resource == "stat_categories":
        path = "/stats/basketball-men/d1"
    elif resource == "stats":
        if not stat_path or not re.fullmatch(r"(individual|team)/\d{1,3}", stat_path):
            raise ValueError("NCAA stats require a category such as individual/20 or team/28.")
        year = season or datetime.now(timezone.utc).year
        period = "current" if year == datetime.now(timezone.utc).year else str(year)
        path = f"/stats/basketball-men/d1/{period}/{stat_path}"
    else:
        raise ValueError("Unsupported NCAA basketball resource.")
    url = f"{base}{path}"
    payload = _get_json(url)
    return {
        "provider": "ncaa_api", "sport": "ncaab", "resource": resource,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "source_url": url, "attribution_required": True, "data": payload,
        "note": "Community API wrapping NCAA.com pages; current OpenAPI documents a 5-requests-per-second public limit per IP. Respect upstream caching and rate limits.",
    }



def _ncaa_game_record(item: dict) -> dict:
    """Handle both nested and flat game objects returned by NCAA.com wrappers."""
    if isinstance(item.get("game"), dict):
        return {**item, **item["game"]}
    return item


def normalize_ncaab_scoreboard(payload: dict, observed_at: str | None = None) -> list[dict]:
    """Normalize NCAA men's D-I scoreboard games to shared event/team observations."""
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    games = payload.get("games") or payload.get("scoreboard", {}).get("games") or []
    rows = []
    for item in games:
        if not isinstance(item, dict):
            continue
        game = _ncaa_game_record(item)
        game_id = game.get("gameID") or game.get("gameId") or game.get("id")
        if game_id is None:
            continue
        event_key = f"ncaab:{game_id}"
        start = game.get("startDate") or game.get("startTime") or game.get("startDateTime")
        status = game.get("gameState") or game.get("gameStatus") or game.get("status") or "scheduled"
        if isinstance(status, dict):
            status = status.get("state") or status.get("description") or str(status)
        teams = []
        for side in ("away", "home"):
            team = game.get(side) or game.get(f"{side}Team") or {}
            if not isinstance(team, dict):
                team = {}
            names = team.get("names") or team.get("name") or {}
            if isinstance(names, dict):
                name = names.get("full") or names.get("short") or names.get("char6") or names.get("default") or ""
            else:
                name = str(names or "")
            team_id = team.get("teamId") or team.get("id") or team.get("sixTeam") or team.get("teamCode") or name
            score = team.get("score")
            teams.append((side, str(team_id or name), str(name or team_id or "Unknown"), score))
        away, home = teams
        rows.append({
            "sport": "ncaab", "league": "NCAA Men's Division I",
            "event_key": event_key, "event_start_at": start,
            "entity_type": "event", "entity_id": str(game_id),
            "entity_name": f"{away[2]} at {home[2]}",
            "metric": "game_status", "value_number": None,
            "value_text": str(status), "unit": "", "source": "ncaa_api",
            "source_record_id": f"{event_key}:status",
            "observed_at": timestamp, "context": {"game_id": str(game_id)},
        })
        for side, team_id, team_name, score in teams:
            if not team_id or score in (None, ""):
                continue
            try:
                numeric_score = float(score)
            except (TypeError, ValueError):
                continue
            rows.append({
                "sport": "ncaab", "league": "NCAA Men's Division I",
                "event_key": event_key, "event_start_at": start,
                "entity_type": "team", "entity_id": team_id,
                "entity_name": team_name, "metric": f"{side}_score",
                "value_number": numeric_score, "value_text": None,
                "unit": "points", "source": "ncaa_api",
                "source_record_id": f"{event_key}:{side}_score",
                "observed_at": timestamp,
                "context": {"side": side, "game_status": str(status)},
            })
    return rows

def nhl_data(resource: str, date_value: str | None = None, game_id: int | None = None,
             team: str | None = None, player_id: int | None = None) -> dict:
    """Fetch NHL scores, schedules, standings, rosters, game details and leaders."""
    base = "https://api-web.nhle.com/v1"
    if resource == "score":
        day = date_value or datetime.now(timezone.utc).date().isoformat()
        path = f"/score/{day}"
    elif resource == "schedule":
        day = date_value or datetime.now(timezone.utc).date().isoformat()
        path = f"/schedule/{day}"
    elif resource == "standings":
        path = "/standings/now"
    elif resource == "roster":
        if not team:
            raise ValueError("A three-letter NHL team abbreviation is required.")
        path = f"/roster/{team.upper()}/current"
    elif resource in {"boxscore", "play_by_play", "landing"}:
        if not game_id:
            raise ValueError("An NHL game id is required.")
        suffix = {"boxscore": "boxscore", "play_by_play": "play-by-play", "landing": "landing"}[resource]
        path = f"/gamecenter/{game_id}/{suffix}"
    elif resource == "player":
        if not player_id:
            raise ValueError("An NHL player id is required.")
        path = f"/player/{player_id}/landing"
    elif resource == "skater_leaders":
        path = "/skater-stats-leaders/current"
    elif resource == "goalie_leaders":
        path = "/goalie-stats-leaders/current"
    else:
        raise ValueError("Unsupported NHL resource.")
    url = f"{base}{path}"
    payload = _get_json(url)
    return {
        "provider": "nhl_web_api", "sport": "nhl", "resource": resource,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "source_url": url, "attribution_required": True, "data": payload,
        "note": "Public NHL web endpoint; not a contractual commercial API. Verify endpoint availability and reuse terms.",
    }



SPORTSCORE_RESOURCES = {
    "match": "match",
    "team": "team",
    "standings": "standings",
    "topscorers": "topscorers",
    "player": "player",
    "leaders": "leaders",
    "team-leaders": "team-leaders",
    "bracket": "bracket",
    "tracker": "tracker",
}


def sportscore_data(
    resource: str,
    sport: str,
    slug: str | None = None,
    match_id: str | None = None,
    limit: int = 20,
    stat: str | None = None,
) -> dict:
    """Fetch one documented SportScore resource with source attribution."""
    if resource not in SPORTSCORE_RESOURCES:
        raise ValueError("Unsupported SportScore resource.")
    supported_sports = {"football", "soccer", "basketball", "cricket", "tennis"}
    provider_sport = "football" if sport == "soccer" else sport
    if provider_sport not in supported_sports:
        raise ValueError("SportScore does not document this sport.")
    if resource in {"team", "standings", "topscorers", "player", "leaders", "team-leaders", "bracket"} and not slug:
        raise ValueError("This resource requires a competition, team, or player slug.")
    if resource == "match" and not match_id and not slug:
        raise ValueError("The match resource requires a match id or slug.")
    if resource == "tracker" and not match_id:
        raise ValueError("The tracker resource requires a match id.")
    params = {"sport": provider_sport}
    if slug:
        params["slug"] = slug
    if match_id:
        params["id"] = match_id
    if resource in {"team", "topscorers", "leaders", "team-leaders"}:
        params["limit"] = str(limit)
    if stat:
        params["stat"] = stat
    url = f"https://sportscore.com/api/widget/{SPORTSCORE_RESOURCES[resource]}/?{urlencode(params)}"
    payload = _get_json(url)
    return {
        "provider": "sportscore",
        "resource": resource,
        "sport": sport,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "source_url": url,
        "attribution_required": True,
        "data": payload,
        "note": "SportScore requires a visible Powered by SportScore attribution link. Coverage varies by competition and sport.",
    }



def event_weather(latitude: float, longitude: float, event_date: str, event_hour: int | None = None) -> dict:
    """Return hourly venue weather for an event date, with an optional local event hour."""
    try:
        target = datetime.strptime(event_date, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError("Event date must use YYYY-MM-DD format.") from exc

    today = datetime.now(timezone.utc).date()
    days_ahead = (target - today).days
    if days_ahead > 16:
        raise ValueError("Open-Meteo forecast is available up to 16 days ahead. Try again closer to game day.")
    endpoint = "https://api.open-meteo.com/v1/forecast" if days_ahead >= 0 else "https://archive-api.open-meteo.com/v1/archive"
    hourly_variables = (
        "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,wind_speed_10m,wind_gusts_10m,weather_code"
        if days_ahead < 0
        else "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation_probability,precipitation,wind_speed_10m,wind_gusts_10m,weather_code"
    )
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "hourly": hourly_variables,
        "start_date": event_date,
        "end_date": event_date,
        "timezone": "auto",
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
        "precipitation_unit": "inch",
    }
    url = f"{endpoint}?{urlencode(params)}"
    payload = _get_json(url)
    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    event_conditions = None
    if event_hour is not None:
        target_time = f"{event_date}T{event_hour:02d}:00"
        if target_time in times:
            index = times.index(target_time)
            event_conditions = {
                key: values[index]
                for key, values in hourly.items()
                if key != "time" and isinstance(values, list) and index < len(values)
            }
            event_conditions["local_time"] = target_time
    return {
        "provider": "open_meteo",
        "source_url": url,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "event_date": event_date,
        "event_hour_local": event_hour,
        "timezone": payload.get("timezone"),
        "latitude": latitude,
        "longitude": longitude,
        "data_type": "forecast" if days_ahead >= 0 else "historical_observation",
        "event_conditions": event_conditions,
        "hourly": hourly,
        "attribution_required": True,
        "attribution_text": "Weather data by Open-Meteo.com",
        "license_note": "Free API access is for non-commercial use. Commercial use requires an appropriate Open-Meteo plan or permission. Weather data requires CC BY 4.0 attribution.",
        "note": "Weather is venue-specific only when the supplied coordinates identify the venue. Forecasts can change; historical observations are not the forecast that bettors saw before the game.",
    }



def normalize_mlb_player_stats(
    payload: dict,
    person_id: int,
    season: int,
    group: str,
    split_type: str,
    observed_at: str | None = None,
) -> list[dict]:
    """Convert MLB numeric stat splits into the common Edgewise observation format."""
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    normalized = []
    for block in payload.get("stats", []):
        for split in block.get("splits", []):
            stat_values = split.get("stat") or {}
            sample_size = stat_values.get("gamesPlayed")
            split_season = str(split.get("season") or season)
            game_info = split.get("game") or {}
            game_pk = game_info.get("gamePk") or split.get("gamePk")
            is_game_log = split_type.strip().casefold().replace("_", "") == "gamelog"
            event_key = f"mlb:{game_pk}" if is_game_log and game_pk is not None else ""
            player_info = split.get("player") or {}
            player_name = (
                split.get("playerName") or player_info.get("fullName")
                or stat_values.get("playerName") or f"Player {person_id}"
            )
            for source_metric, raw_value in stat_values.items():
                if isinstance(raw_value, bool) or raw_value is None:
                    continue
                try:
                    numeric_value = float(raw_value)
                except (TypeError, ValueError):
                    continue
                metric = re.sub(r"(?<!^)(?=[A-Z])", "_", source_metric).lower()
                if metric == "strike_outs":
                    metric = "strikeouts"
                normalized.append({
                    "sport": "baseball",
                    "league": "MLB",
                    "event_key": event_key,
                    "event_start_at": None,
                    "entity_type": "player",
                    "entity_id": str(person_id),
                    "entity_name": str(player_name),
                    "metric": metric,
                    "value_number": numeric_value,
                    "value_text": None,
                    "unit": "",
                    "source": "mlb_stats_api",
                    "source_record_id": f"{person_id}:{event_key or split_season}:{group}:{split_type}:{metric}",
                    "observed_at": timestamp,
                    "context": {
                        "season": split_season,
                        "group": group,
                        "split": split_type,
                        "stat_scope": "game" if event_key else "season" if split_type.casefold() == "season" else "unknown",
                        "game_pk": str(game_pk) if game_pk is not None else None,
                        "game_date": split.get("date"),
                        "games_played": sample_size,
                    },
                })
    return normalized


def normalize_mlb_scoreboard(payload: dict, game_date: str, observed_at: str | None = None) -> list[dict]:
    """Normalize MLB schedule, game status and team scores into event/team observations."""
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    rows = []
    for date_block in payload.get("dates", []):
        for game in date_block.get("games", []):
            game_pk = game.get("gamePk")
            if game_pk is None:
                continue
            event_key = f"mlb:{game_pk}"
            game_start = game.get("gameDate")
            status = game.get("status") or {}
            status_text = status.get("detailedState") or status.get("abstractGameState") or ""
            for metric, value in (
                ("game_status", status_text),
                ("game_abstract_status", status.get("abstractGameState") or ""),
            ):
                if value:
                    rows.append({
                        "sport": "baseball", "league": "MLB", "event_key": event_key,
                        "event_start_at": game_start, "entity_type": "event",
                        "entity_id": str(game_pk), "entity_name": game.get("description") or "",
                        "metric": metric, "value_number": None, "value_text": str(value),
                        "unit": "", "source": "mlb_stats_api",
                        "source_record_id": f"{event_key}:{game_date}:{metric}",
                        "observed_at": timestamp,
                        "context": {"game_date": game_date, "game_type": game.get("gameType")},
                    })
            teams = game.get("teams") or {}
            for side in ("away", "home"):
                team_data = teams.get(side) or {}
                team = team_data.get("team") or {}
                team_id = team.get("id")
                if team_id is None:
                    continue
                team_name = team.get("name") or ""
                score = team_data.get("score")
                rows.append({
                    "sport": "baseball", "league": "MLB", "event_key": event_key,
                    "event_start_at": game_start, "entity_type": "team",
                    "entity_id": str(team_id), "entity_name": team_name,
                    "metric": f"{side}_score", "value_number": float(score) if score is not None else None,
                    "value_text": None, "unit": "runs", "source": "mlb_stats_api",
                    "source_record_id": f"{event_key}:{game_date}:{side}_score",
                    "observed_at": timestamp,
                    "context": {"side": side, "game_status": status_text},
                })
    return rows


def mlb_scoreboard(game_date: str) -> dict:
    """Fetch official MLB schedule and normalize event status and team scores."""
    datetime.strptime(game_date, "%Y-%m-%d")
    params = urlencode({"sportId": 1, "date": game_date, "hydrate": "team,linescore"})
    url = f"https://statsapi.mlb.com/api/v1/schedule?{params}"
    payload = _get_json(url)
    checked_at = datetime.now(timezone.utc).isoformat()
    return {
        "provider": "mlb_stats_api", "sport": "baseball", "date": game_date,
        "checked_at": checked_at, "source_url": url, "data": payload,
        "normalized_observations": normalize_mlb_scoreboard(payload, game_date, checked_at),
        "games_returned": sum(len(block.get("games", [])) for block in payload.get("dates", [])),
    }


def mlb_player_stats(person_id: int, season: int, group: str = "hitting", stats: str = "season") -> dict:
    """Fetch a player's MLB season stats or game log from the public MLB Stats API."""
    if group not in {"hitting", "pitching", "fielding"}:
        raise ValueError("MLB stats group must be hitting, pitching, or fielding.")
    if stats not in {"season", "gameLog", "yearByYear"}:
        raise ValueError("Unsupported MLB stats split.")
    params = urlencode({"stats": stats, "group": group, "season": season})
    url = f"https://statsapi.mlb.com/api/v1/people/{person_id}/stats?{params}"
    payload = _get_json(url)
    return {
        "provider": "mlb_stats_api",
        "resource": "player_stats",
        "person_id": person_id,
        "season": season,
        "group": group,
        "split": stats,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "source_url": url,
        "attribution_required": False,
        "data": payload,
        "normalized_observations": normalize_mlb_player_stats(
            payload, person_id, season, group, stats
        ),
        "note": "MLB-only official statistics. Confirm season/split and sample size before comparing players. normalized_observations are formatted for the Edgewise observation import endpoint.",
    }


def normalize_mlb_roster(
    payload: dict,
    team_id: int,
    season: int,
    roster_type: str,
    observed_at: str | None = None,
) -> list[dict]:
    """Map MLB roster membership and position/status into source-attributed observations."""
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    normalized = []
    for entry in payload.get("roster", []):
        person = entry.get("person") or {}
        player_id = person.get("id")
        if player_id is None:
            continue
        position = entry.get("position") or {}
        status = entry.get("status") or {}
        player_name = person.get("fullName") or ""
        position_name = position.get("abbreviation") or position.get("name") or ""
        status_name = status.get("description") or status.get("code") or roster_type
        for metric, value in (
            ("roster_status", status_name),
            ("roster_position", position_name),
        ):
            if not value:
                continue
            normalized.append({
                "sport": "baseball",
                "league": "MLB",
                "event_key": "",
                "event_start_at": None,
                "entity_type": "player",
                "entity_id": str(player_id),
                "entity_name": player_name,
                "metric": metric,
                "value_number": None,
                "value_text": str(value),
                "unit": "",
                "source": "mlb_stats_api",
                "source_record_id": f"team:{team_id}:season:{season}:{roster_type}:player:{player_id}:{metric}",
                "observed_at": timestamp,
                "context": {
                    "team_id": team_id,
                    "season": season,
                    "roster_type": roster_type,
                },
            })
    return normalized


def mlb_team_roster(team_id: int, season: int, roster_type: str = "active") -> dict:
    """Fetch a team's MLB roster for a season."""
    if roster_type not in {"active", "40Man", "nonRoster"}:
        raise ValueError("Roster type must be active, 40Man, or nonRoster.")
    params = urlencode({"rosterType": roster_type, "season": season})
    url = f"https://statsapi.mlb.com/api/v1/teams/{team_id}/roster?{params}"
    payload = _get_json(url)
    return {
        "provider": "mlb_stats_api",
        "resource": "team_roster",
        "team_id": team_id,
        "season": season,
        "roster_type": roster_type,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "source_url": url,
        "attribution_required": False,
        "data": payload,
        "normalized_observations": normalize_mlb_roster(
            payload, team_id, season, roster_type
        ),
    }
