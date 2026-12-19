"""Free public sports-data source registry and lightweight live scoreboard adapters.

These adapters intentionally expose source attribution and limitations. They do not
pretend that every sport has the same depth of free data.
"""
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import json

PROVIDERS = [
    {
        "id": "mlb_stats_api",
        "name": "MLB Stats API",
        "sports": ["baseball"],
        "data": ["schedules", "scores", "teams", "rosters", "players", "game_feeds", "historical_stats"],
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
        "data": ["historical_play_by_play", "player_stats", "rosters", "schedules"],
        "access": "Free open data",
        "freshness": "Historical and season data; not a real-time sportsbook feed",
        "limitations": "NFL only. Dataset-specific licensing and refresh cadence apply.",
        "kind": "open_data",
        "url": "https://github.com/nflverse/nflverse-data",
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
    if resource in {"match", "tracker"} and not match_id and not slug:
        raise ValueError("This resource requires a match id or slug.")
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
