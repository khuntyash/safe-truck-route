"""Post a plan to the local or hosted app and print a short summary.

It geocodes the origin and destination through the app's own /api/geocode/
(top result), then calls /api/plan/. Use it to check the app by hand and to
pre-warm the cache before a demo.

Examples (Git Bash, from the repo root):
    .venv/Scripts/python scripts/try_plan.py
    .venv/Scripts/python scripts/try_plan.py --origin "Chicago, IL" --dest "Minneapolis, MN" --interval 10
    .venv/Scripts/python scripts/try_plan.py --base-url https://<your-app>.onrender.com
"""

import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

GEOCODE_TIMEOUT_S = 90  # the free server can take about 60 s to wake up
PLAN_TIMEOUT_S = 90


def next_full_utc_hour() -> str:
    now = datetime.now(timezone.utc)
    nxt = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return nxt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Try the /api/plan/ endpoint and print a summary.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="app URL (default: local server)")
    parser.add_argument("--origin", default="Dallas, TX", help="origin as text (geocoded by the app)")
    parser.add_argument("--dest", default="Denver, CO", help="destination as text (geocoded by the app)")
    parser.add_argument("--load", type=int, default=38000, help="load weight in lb (default 38000)")
    parser.add_argument("--interval", type=int, default=25, help="checkpoint interval in miles: 10, 25 or 50")
    parser.add_argument("--depart", default=None, help="departure, ISO UTC (default: the next full UTC hour)")
    return parser.parse_args()


def print_error(response: requests.Response) -> None:
    """Print the error JSON (or the raw text if it is not JSON)."""
    print(f"HTTP {response.status_code}")
    try:
        print(json.dumps(response.json(), indent=2))
    except ValueError:
        print(response.text[:500])


def geocode(base_url: str, text: str) -> dict | None:
    """Top geocode result {label, lat, lon} from the app, or None."""
    response = requests.get(f"{base_url}/api/geocode/", params={"q": text}, timeout=GEOCODE_TIMEOUT_S)
    if response.status_code != 200:
        print(f"Geocode failed for {text!r}:")
        print_error(response)
        return None
    results = response.json().get("results") or []
    if not results:
        print(f"No place found for {text!r}.")
        return None
    return results[0]


def format_duration(seconds: int) -> str:
    minutes = (int(seconds) + 30) // 60
    hours, mins = divmod(minutes, 60)
    return f"{hours} h {mins} min"


def print_summary(body: dict) -> None:
    request = body["request"]
    print(f"Trip: {request['origin']['label']} -> {request['destination']['label']}")
    print(
        f"Departure: {request['departure_iso']} (depart now: {request['depart_now']}), "
        f"load {request['load_lb']} lb, truck {request['vehicle_weight_kg']} kg, "
        f"every {request['interval_miles']} mi"
    )
    if body.get("synthetic_weather"):
        print("NOTE: synthetic weather (FAKE_WEATHER=true)")
    for warning in body["warnings"]:
        print(f"Warning: {warning}")

    print("Routes (by rank):")
    for route in sorted(body["routes"], key=lambda r: r["rank"]):
        stats = route["stats"]
        avg = "n/a" if stats["avg_risk"] is None else f"{stats['avg_risk']:.1f}"  # the API uses 1 decimal
        mark = "*" if route["recommended"] else " "
        via = ""
        if route["via"]:
            via = f" (detour via {route['via']['lat']:.2f}, {route['via']['lon']:.2f})"
        print(
            f" {mark} #{route['rank']} {route['label']}{via}: {route['distance_mi']} mi, "
            f"{format_duration(route['duration_s'])} driving + {format_duration(route.get('rest_s', 0))} rest, "
            f"no travel {stats['no_travel_miles']} mi, severe {stats['severe_miles']} mi, "
            f"high {stats['high_miles']} mi, moderate {stats['moderate_miles']} mi, "
            f"unknown {stats['unknown_miles']} mi, avg {avg}, {len(route['checkpoints'])} checkpoints"
        )

    rec = body["recommendation"]
    print(f"Recommendation: route id {rec['route_id']}, status {rec['status']}")
    print(f"Reason: {rec['reason']}")

    grid = body["heatmap"]
    if grid is None:
        print("Heatmap: none")
    else:
        print(
            f"Heatmap: {len(grid['cells'])} cells of {grid['cell_deg']} deg, "
            f"start {grid['start_iso']} ({grid.get('window_start', 'now')}), "
            f"departure offset {grid['departure_offset_h']} h"
        )


def main() -> int:
    args = parse_args()
    base_url = args.base_url.rstrip("/")

    try:
        origin = geocode(base_url, args.origin)
        destination = geocode(base_url, args.dest)
        if origin is None or destination is None:
            return 1

        body = {
            "origin": origin,
            "destination": destination,
            "departure_iso": args.depart or next_full_utc_hour(),
            "load_lb": args.load,
            "interval_miles": args.interval,
        }
        started = time.monotonic()
        response = requests.post(f"{base_url}/api/plan/", json=body, timeout=PLAN_TIMEOUT_S)
        elapsed = time.monotonic() - started
    except requests.RequestException as error:
        print(f"Could not reach {base_url}: {type(error).__name__}")
        return 1

    print(f"POST /api/plan/ -> HTTP {response.status_code} in {elapsed:.1f} s")
    if response.status_code != 200:
        print_error(response)
        return 1
    print_summary(response.json())
    return 0


if __name__ == "__main__":
    sys.exit(main())
