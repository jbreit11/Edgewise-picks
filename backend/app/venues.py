"""Curated venue metadata used to avoid applying outdoor weather to enclosed games.

Only well-established venue facts are listed. A retractable roof's game-time position is
not inferred from the roof type; it remains unknown until a trustworthy event-specific
source confirms it.
"""
import re
from copy import deepcopy

VENUES = [
    {
        "id": "lambeau_field", "name": "Lambeau Field",
        "aliases": ["Lambeau", "Green Bay Packers"],
        "city": "Green Bay", "state": "Wisconsin", "country": "USA",
        "sport": ["football"], "roof_type": "open_air", "enclosed": False,
        "coordinates": {"latitude": 44.5013, "longitude": -88.0622},
        "weather_rule": "Outdoor conditions can affect play.",
    },
    {
        "id": "soldier_field", "name": "Soldier Field",
        "aliases": ["Chicago Bears"],
        "city": "Chicago", "state": "Illinois", "country": "USA",
        "sport": ["football"], "roof_type": "open_air", "enclosed": False,
        "coordinates": {"latitude": 41.8623, "longitude": -87.6167},
        "weather_rule": "Outdoor conditions can affect play.",
    },
    {
        "id": "allegiant_stadium", "name": "Allegiant Stadium",
        "aliases": ["Las Vegas Raiders Stadium", "Raiders"],
        "city": "Las Vegas", "state": "Nevada", "country": "USA",
        "sport": ["football"], "roof_type": "fixed_dome", "enclosed": True,
        "coordinates": {"latitude": 36.0909, "longitude": -115.1833},
        "weather_rule": "Outdoor weather should not be applied to on-field conditions.",
    },
    {
        "id": "caesars_superdome", "name": "Caesars Superdome",
        "aliases": ["Mercedes-Benz Superdome", "Superdome", "New Orleans Saints"],
        "city": "New Orleans", "state": "Louisiana", "country": "USA",
        "sport": ["football"], "roof_type": "fixed_dome", "enclosed": True,
        "coordinates": {"latitude": 29.9511, "longitude": -90.0812},
        "weather_rule": "Outdoor weather should not be applied to on-field conditions.",
    },
    {
        "id": "us_bank_stadium", "name": "U.S. Bank Stadium",
        "aliases": ["US Bank Stadium", "Minnesota Vikings"],
        "city": "Minneapolis", "state": "Minnesota", "country": "USA",
        "sport": ["football"], "roof_type": "fixed_dome", "enclosed": True,
        "coordinates": {"latitude": 44.9738, "longitude": -93.2577},
        "weather_rule": "Outdoor weather should not be applied to on-field conditions.",
    },
    {
        "id": "ford_field", "name": "Ford Field",
        "aliases": ["Detroit Lions"],
        "city": "Detroit", "state": "Michigan", "country": "USA",
        "sport": ["football"], "roof_type": "fixed_dome", "enclosed": True,
        "coordinates": {"latitude": 42.3400, "longitude": -83.0456},
        "weather_rule": "Outdoor weather should not be applied to on-field conditions.",
    },
    {
        "id": "att_stadium", "name": "AT&T Stadium",
        "aliases": ["Cowboys Stadium", "Dallas Cowboys"],
        "city": "Arlington", "state": "Texas", "country": "USA",
        "sport": ["football"], "roof_type": "retractable", "enclosed": True,
        "coordinates": {"latitude": 32.7473, "longitude": -97.0945},
        "weather_rule": "Use outdoor weather only when the roof is confirmed open.",
    },
    {
        "id": "lucas_oil_stadium", "name": "Lucas Oil Stadium",
        "aliases": ["Indianapolis Colts"],
        "city": "Indianapolis", "state": "Indiana", "country": "USA",
        "sport": ["football"], "roof_type": "retractable", "enclosed": True,
        "coordinates": {"latitude": 39.7601, "longitude": -86.1639},
        "weather_rule": "Use outdoor weather only when the roof is confirmed open.",
    },
    {
        "id": "mercedes_benz_stadium", "name": "Mercedes-Benz Stadium",
        "aliases": ["Atlanta Falcons", "Atlanta United"],
        "city": "Atlanta", "state": "Georgia", "country": "USA",
        "sport": ["football", "soccer"], "roof_type": "retractable", "enclosed": True,
        "coordinates": {"latitude": 33.7554, "longitude": -84.4008},
        "weather_rule": "Use outdoor weather only when the roof is confirmed open.",
    },
    {
        "id": "nrg_stadium", "name": "NRG Stadium",
        "aliases": ["Reliant Stadium", "Houston Texans"],
        "city": "Houston", "state": "Texas", "country": "USA",
        "sport": ["football"], "roof_type": "retractable", "enclosed": True,
        "coordinates": {"latitude": 29.6847, "longitude": -95.4107},
        "weather_rule": "Use outdoor weather only when the roof is confirmed open.",
    },
    {
        "id": "state_farm_stadium", "name": "State Farm Stadium",
        "aliases": ["University of Phoenix Stadium", "Arizona Cardinals"],
        "city": "Glendale", "state": "Arizona", "country": "USA",
        "sport": ["football"], "roof_type": "retractable", "enclosed": True,
        "coordinates": {"latitude": 33.5276, "longitude": -112.2626},
        "weather_rule": "Use outdoor weather only when the roof is confirmed open.",
    },
    {
        "id": "globe_life_field", "name": "Globe Life Field",
        "aliases": ["Texas Rangers"],
        "city": "Arlington", "state": "Texas", "country": "USA",
        "sport": ["baseball"], "roof_type": "retractable", "enclosed": True,
        "coordinates": {"latitude": 32.7473, "longitude": -97.0820},
        "weather_rule": "Use outdoor weather only when the roof is confirmed open.",
    },
    {
        "id": "minute_maid_park", "name": "Daikin Park",
        "aliases": ["Minute Maid Park", "Enron Field", "Houston Astros"],
        "city": "Houston", "state": "Texas", "country": "USA",
        "sport": ["baseball"], "roof_type": "retractable", "enclosed": True,
        "coordinates": {"latitude": 29.7573, "longitude": -95.3555},
        "weather_rule": "Use outdoor weather only when the roof is confirmed open.",
    },
    {
        "id": "chase_field", "name": "Chase Field",
        "aliases": ["Bank One Ballpark", "Arizona Diamondbacks"],
        "city": "Phoenix", "state": "Arizona", "country": "USA",
        "sport": ["baseball"], "roof_type": "retractable", "enclosed": True,
        "coordinates": {"latitude": 33.4455, "longitude": -112.0667},
        "weather_rule": "Use outdoor weather only when the roof is confirmed open.",
    },
    {
        "id": "loanDepot_park", "name": "loanDepot park",
        "aliases": ["Marlins Park", "Miami Marlins"],
        "city": "Miami", "state": "Florida", "country": "USA",
        "sport": ["baseball"], "roof_type": "retractable", "enclosed": True,
        "coordinates": {"latitude": 25.7781, "longitude": -80.2197},
        "weather_rule": "Outdoor weather should not be applied to on-field conditions.",
    },
    {
        "id": "rogers_centre", "name": "Rogers Centre",
        "aliases": ["SkyDome", "Toronto Blue Jays"],
        "city": "Toronto", "state": "Ontario", "country": "Canada",
        "sport": ["baseball"], "roof_type": "retractable", "enclosed": True,
        "coordinates": {"latitude": 43.6414, "longitude": -79.3894},
        "weather_rule": "Use outdoor weather only when the roof is confirmed open.",
    },
    {
        "id": "t_mobile_park", "name": "T-Mobile Park",
        "aliases": ["Safeco Field", "Seattle Mariners"],
        "city": "Seattle", "state": "Washington", "country": "USA",
        "sport": ["baseball"], "roof_type": "retractable_canopy", "enclosed": False,
        "coordinates": {"latitude": 47.5914, "longitude": -122.3325},
        "weather_rule": "Canopy is not a sealed dome; rain and temperature exposure need separate treatment.",
    },
]

def _key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())

def find_venue(name: str) -> dict:
    target = _key(name)
    for venue in VENUES:
        if target == _key(venue["name"]) or target == _key(venue["id"]):
            return deepcopy(venue)
        if any(target == _key(alias) for alias in venue["aliases"]):
            return deepcopy(venue)
    return {
        "id": None,
        "name": name,
        "roof_type": "unknown",
        "enclosed": None,
        "roof_status": "unknown",
        "weather_impact": "unknown",
        "coordinates": None,
        "note": "Venue roof and enclosure have not been verified. Do not assume outdoor weather affects play.",
    }

def annotate_roof_status(venue: dict, roof_status: str | None = None) -> dict:
    result = deepcopy(venue)
    if result.get("roof_type") == "fixed_dome":
        result["roof_status"] = "closed"
        result["weather_impact"] = "not_applicable_to_play"
    elif result.get("roof_type") in ("retractable", "retractable_canopy"):
        status = roof_status if roof_status in ("open", "closed") else "unknown"
        result["roof_status"] = status
        result["weather_impact"] = (
            "outdoor_conditions_apply" if status == "open"
            else "weather_sheltered" if status == "closed" and result.get("enclosed")
            else "partial_weather_exposure" if status == "closed"
            else "unknown_until_roof_status_confirmed"
        )
    elif result.get("roof_type") == "open_air":
        result["roof_status"] = "open"
        result["weather_impact"] = "outdoor_conditions_apply"
    else:
        result["roof_status"] = "unknown"
        result["weather_impact"] = "unknown"
    return result
