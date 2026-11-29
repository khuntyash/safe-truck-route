"""Day-1 smoke test for the TomTom Routing and Geocoding APIs.

It answers five questions we had before building the TomTom client:
1. How many routes come back with maxAlternatives=2?
2. Does progress[] have one entry per point, with distanceInMeters?
3. With a via point (2 legs), do the legs share the joining point, and what
   does the last pointIndex count?
4. Does departAt accept a +00:00 offset?
5. What does TomTom do with a departAt 5 minutes in the past?

It saves the raw responses as test fixtures (they replace the synthetic ones).

Key safety: the key is read from the repo-root .env. This script never prints
the key or any URL (TomTom URLs contain the key), and never calls
raise_for_status(), because its error text contains the URL.

Run from the repo root (Git Bash):
    .venv/Scripts/python scripts/smoke_tomtom.py
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import environ
import requests

REPO_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = REPO_DIR / ".env"
FIXTURE_DIR = REPO_DIR / "backend" / "planner" / "tests" / "fixtures"
PLACEHOLDER_KEYS = {"", "your_tomtom_key_here"}

ROUTING_URL = "https://api.tomtom.com/routing/1/calculateRoute/{locations}/json"
GEOCODE_URL = "https://api.tomtom.com/search/2/geocode/{query}.json"
TIMEOUT_S = 20

ASSUMED_TARE_KG = 15000
LOAD_LB = 38000
LB_TO_KG = 0.45359237
VEHICLE_WEIGHT_KG = round(ASSUMED_TARE_KG + LOAD_LB * LB_TO_KG)  # 32237

DALLAS = (32.7767, -96.7970)
AMARILLO = (35.2220, -101.8313)
DENVER = (39.7392, -104.9903)
# The straight-line midpoint of Dallas -> Denver, the first via point the fallback tries
# (planner.services.alternatives.straight_line_midpoint gives the same point).
STRAIGHT_MIDPOINT = (36.3277, -100.7106)
CHEYENNE = (41.1400, -104.8202)
SALT_LAKE_CITY = (40.7608, -111.8910)
CHICAGO = (41.8781, -87.6298)
MINNEAPOLIS = (44.9778, -93.2650)


def load_key() -> str:
    """Read TOMTOM_API_KEY from the repo-root .env. Exit if it is missing or still the placeholder."""
    if ENV_PATH.exists():
        environ.Env.read_env(str(ENV_PATH))
    key = os.environ.get("TOMTOM_API_KEY", "").strip()
    if key in PLACEHOLDER_KEYS or key.startswith("your_"):
        sys.exit(
            "TOMTOM_API_KEY is missing or still the placeholder in .env.\n"
            "Put your real key in the repo-root .env file yourself, then run this script again."
        )
    return key


def rfc3339_utc(moment: datetime) -> str:
    """Format like 2026-12-01T14:00:00+00:00."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def route_params(key: str, depart_at: str, max_alternatives: int) -> list[tuple[str, str]]:
    """The same query parameters as tomtom.build_route_params (a list, so one name can appear twice)."""
    params = [("key", key), ("maxAlternatives", str(max_alternatives))]
    if max_alternatives > 0:
        params.append(("alternativeType", "anyRoute"))
    params += [
        ("travelMode", "truck"),
        ("vehicleCommercial", "true"),
        ("vehicleWeight", str(VEHICLE_WEIGHT_KG)),
        ("routeType", "fastest"),
        ("departAt", depart_at),
        ("routeRepresentation", "polyline"),
        ("extendedRouteRepresentation", "distance"),
        ("extendedRouteRepresentation", "travelTime"),
    ]
    return params


def get(session: requests.Session, url: str, params) -> requests.Response | None:
    """GET without ever showing the URL. Returns None on a network error."""
    try:
        return session.get(url, params=params, timeout=TIMEOUT_S)
    except requests.RequestException as error:
        # Print only the error type: the error text can contain the URL with the key.
        print(f"Request failed: {type(error).__name__} (timeout or network error)")
        return None


def error_description(response: requests.Response) -> str:
    """The error part of a TomTom error body (never the URL)."""
    try:
        body = response.json()
    except ValueError:
        return "(no JSON body)"
    if not isinstance(body, dict):
        return "(unexpected JSON)"
    parts = {}
    for name in ("error", "detailedError"):
        if name in body:
            parts[name] = body[name]
    return json.dumps(parts) if parts else "(no error fields)"


def calculate_route(session, key, stops, depart_at, max_alternatives) -> requests.Response | None:
    locations = ":".join(f"{lat},{lon}" for lat, lon in stops)
    return get(session, ROUTING_URL.format(locations=locations), route_params(key, depart_at, max_alternatives))


def save_fixture(name: str, body: dict, key: str) -> None:
    """Save the raw JSON, but never if it somehow contains the key."""
    text = json.dumps(body, indent=1)
    if key in text:
        print(f"NOT saved {name}: the response contains the key.")
        return
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    path = FIXTURE_DIR / name
    path.write_text(text, encoding="utf-8")
    print("Saved fixture:", path.relative_to(REPO_DIR))


def joined_points(route: dict) -> list[dict]:
    points = []
    for leg in route.get("legs", []):
        points.extend(leg.get("points", []))
    return points


def main_route_check(session, key, depart_at) -> None:
    print("=== 1. Dallas -> Denver, maxAlternatives=2 ===")
    print("departAt:", depart_at, "| vehicleWeight:", VEHICLE_WEIGHT_KG)
    response = calculate_route(session, key, [DALLAS, DENVER], depart_at, 2)
    if response is None:
        return
    print("HTTP status:", response.status_code)
    if response.status_code != 200:
        print("Error:", error_description(response))
        return

    body = response.json()
    routes = body.get("routes", [])
    print("Number of routes:", len(routes))
    for number, route in enumerate(routes):
        summary = route.get("summary", {})
        points = joined_points(route)
        progress = route.get("progress")
        print(f"--- Route {number} ---")
        print("  lengthInMeters:", summary.get("lengthInMeters"))
        print("  travelTimeInSeconds:", summary.get("travelTimeInSeconds"))
        print("  departureTime / arrivalTime:", summary.get("departureTime"), "/", summary.get("arrivalTime"))
        print("  legs:", len(route.get("legs", [])))
        print("  total points (all legs joined):", len(points))
        print("  progress exists:", bool(progress))
        if progress:
            print("  keys of progress[0]:", sorted(progress[0].keys()))
            print("  len(progress) vs total points:", len(progress), "vs", len(points))
            print(
                "  last progress distanceInMeters vs lengthInMeters:",
                progress[-1].get("distanceInMeters"),
                "vs",
                summary.get("lengthInMeters"),
            )
            print("  first / last pointIndex:", progress[0].get("pointIndex"), "/", progress[-1].get("pointIndex"))
    save_fixture("tomtom_dallas_denver.json", body, key)


def via_check(session, key, depart_at) -> None:
    print()
    print("=== 2. Dallas -> Amarillo -> Denver (via), maxAlternatives=0 ===")
    response = calculate_route(session, key, [DALLAS, AMARILLO, DENVER], depart_at, 0)
    if response is None:
        return
    print("HTTP status:", response.status_code)
    if response.status_code != 200:
        print("Error:", error_description(response))
        return

    body = response.json()
    route = body["routes"][0]
    legs = route.get("legs", [])
    print("Number of legs:", len(legs))
    print("Points per leg:", [len(leg.get("points", [])) for leg in legs])
    if len(legs) >= 2:
        shared = legs[0]["points"][-1] == legs[1]["points"][0]
        print("Last point of leg 1 == first point of leg 2:", shared)
    progress = route.get("progress") or []
    total = len(joined_points(route))
    if progress:
        print("Last pointIndex vs (joined points - 1):", progress[-1].get("pointIndex"), "vs", total - 1)
        print("(If last pointIndex == joined points - 1 - (legs - 1), TomTom counts the join point once.)")
    else:
        print("No progress array in the via response.")
    save_fixture("tomtom_via.json", body, key)


def midpoint_detour_check(session, key, depart_at) -> None:
    """The route the via-waypoint fallback tries first: Dallas -> straight-line midpoint -> Denver."""
    print()
    print("=== 2b. Dallas -> straight-line midpoint -> Denver (fallback detour), maxAlternatives=0 ===")
    response = calculate_route(session, key, [DALLAS, STRAIGHT_MIDPOINT, DENVER], depart_at, 0)
    if response is None:
        return
    print("HTTP status:", response.status_code)
    if response.status_code != 200:
        print("Error:", error_description(response))
        return
    body = response.json()
    summary = body["routes"][0]["summary"]
    print("lengthInMeters:", summary["lengthInMeters"], "| travelTimeInSeconds:", summary["travelTimeInSeconds"])
    save_fixture("tomtom_dallas_denver_detour.json", body, key)


def past_departure_check(session, key) -> None:
    print()
    print("=== 3. Dallas -> Denver with departAt 5 minutes in the past ===")
    depart_at = rfc3339_utc(datetime.now(timezone.utc) - timedelta(minutes=5))
    print("departAt:", depart_at)
    response = calculate_route(session, key, [DALLAS, DENVER], depart_at, 2)
    if response is None:
        return
    print("HTTP status:", response.status_code)
    if response.status_code != 200:
        print("Error:", error_description(response))
    else:
        print("Accepted. Number of routes:", len(response.json().get("routes", [])))


def route_count_check(session, key, depart_at, name, origin, dest) -> None:
    response = calculate_route(session, key, [origin, dest], depart_at, 2)
    if response is None:
        return
    if response.status_code != 200:
        print(f"{name}: HTTP {response.status_code}, error: {error_description(response)}")
        return
    print(f"{name}: {len(response.json().get('routes', []))} routes")


def geocode_check(session, key) -> None:
    print()
    print('=== 5. Geocode "Denver, CO" (countrySet=US, limit=5) ===')
    url = GEOCODE_URL.format(query=quote("Denver, CO", safe=""))
    response = get(session, url, [("key", key), ("countrySet", "US"), ("limit", "5")])
    if response is None:
        return
    print("HTTP status:", response.status_code)
    if response.status_code != 200:
        print("Error:", error_description(response))
        return
    for result in response.json().get("results", []):
        address = result.get("address", {})
        position = result.get("position", {})
        print(f"  {address.get('freeformAddress')}: lat={position.get('lat')}, lon={position.get('lon')}")


def main() -> None:
    key = load_key()
    tomorrow = datetime.now(timezone.utc).date() + timedelta(days=1)
    depart_at = rfc3339_utc(datetime(tomorrow.year, tomorrow.month, tomorrow.day, 14, 0, tzinfo=timezone.utc))

    # Calls run one after another (TomTom allows about 5 per second).
    with requests.Session() as session:
        main_route_check(session, key, depart_at)
        via_check(session, key, depart_at)
        midpoint_detour_check(session, key, depart_at)
        past_departure_check(session, key)
        print()
        print("=== 4. Route counts with maxAlternatives=2 ===")
        route_count_check(session, key, depart_at, "Cheyenne, WY -> Salt Lake City, UT", CHEYENNE, SALT_LAKE_CITY)
        route_count_check(session, key, depart_at, "Chicago, IL -> Minneapolis, MN", CHICAGO, MINNEAPOLIS)
        geocode_check(session, key)


if __name__ == "__main__":
    main()
