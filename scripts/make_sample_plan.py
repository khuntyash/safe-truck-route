"""Write frontend/src/dev/samplePlan.json: a full plan with SYNTHETIC weather.

The frontend uses this file to build the map, cards, heatmap and slider without
calling the API. It has exactly the real response shape (see frontend/src/types.ts).

- Routes: the saved real TomTom answers (no network): 2 Dallas to Denver routes
  plus the via-waypoint detour the fallback adds as Route C.
- Weather: fake_weather (deterministic, no network, no quota).
- Departure: 3 hours after now (floored to the hour), load 42,000 lb, 25-mile interval.

Run from the repo root (Git Bash):
    .venv/Scripts/python scripts/make_sample_plan.py
"""

import json
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_DIR / "backend"
FIXTURES = BACKEND_DIR / "planner" / "tests" / "fixtures"
FIXTURE = FIXTURES / "tomtom_dallas_denver.json"
DETOUR_FIXTURE = FIXTURES / "tomtom_dallas_denver_detour.json"
DETOUR_VIA = {"lat": 36.3277, "lon": -100.7106}  # the straight-line midpoint
OUTPUT = REPO_DIR / "frontend" / "src" / "dev" / "samplePlan.json"

# The backend modules import Django pieces, so use the test settings (no real key needed).
sys.path.insert(0, str(BACKEND_DIR))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings_test")

import django  # noqa: E402

django.setup()

from planner.services import fake_weather, plan, tomtom, weather  # noqa: E402

SECONDS_PER_DAY = 86400
LOAD_LB = 42000
INTERVAL_MILES = 25
TARE_KG = 15000
HOURS_UNTIL_DEPARTURE = 3


def make_series_for(start_unix: int):
    """A series_for(points) function that returns fake weather for every point."""

    def series_for(points):
        return {
            point: fake_weather.series(point[0], point[1], start_unix, weather.SERIES_HOURS) for point in points
        }

    return series_for


def main() -> int:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    routes = []
    for route in tomtom.parse_response(data):
        routes.append({**route, "source": "tomtom", "via": None})
    detour = tomtom.parse_response(json.loads(DETOUR_FIXTURE.read_text(encoding="utf-8")))[0]
    routes.append({**detour, "source": "via_waypoint", "via": DETOUR_VIA})

    now = datetime.now(timezone.utc).replace(microsecond=0)
    departure = now.replace(minute=0, second=0) + timedelta(hours=HOURS_UNTIL_DEPARTURE)
    # Same window as the real series: from yesterday 00:00 UTC (weather.PAST_DAYS).
    day_start_unix = int(now.timestamp()) // SECONDS_PER_DAY * SECONDS_PER_DAY
    series_start_unix = day_start_unix - weather.PAST_DAYS * SECONDS_PER_DAY

    req = {
        "origin": {"label": "Dallas, TX", "lat": 32.7767, "lon": -96.797},
        "destination": {"label": "Denver, CO", "lat": 39.7392, "lon": -104.9903},
        "departure_utc": departure,
        "depart_now": False,
        "load_lb": LOAD_LB,
        "interval_miles": INTERVAL_MILES,
        "vehicle_weight_kg": plan.vehicle_weight_kg(LOAD_LB, TARE_KG),
        "assumed_tare_kg": TARE_KG,
        "synthetic_weather": True,
        "weather_source": plan.WEATHER_SYNTHETIC,
    }
    result = plan.assemble_plan(req, routes, make_series_for(series_start_unix), now)

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")

    # A short summary, so you can check the file without opening it.
    print(f"Wrote {OUTPUT.relative_to(REPO_DIR)}")
    print(f"Recommendation: route {result['recommendation']['route_id']} "
          f"({result['recommendation']['status']}): {result['recommendation']['reason']}")
    for route in result["routes"]:
        levels = Counter(cp["risk"] for cp in route["checkpoints"])
        print(
            f"  {route['label']}: rank {route['rank']}, {route['distance_mi']} mi, "
            f"{len(route['checkpoints'])} checkpoints, levels {dict(sorted(levels.items(), key=str))}"
        )
    grid = result["heatmap"]
    if grid is None:
        print("Heatmap: none")
    else:
        heat_levels = Counter(value for row in grid["risk"] for value in row)
        print(
            f"Heatmap: {len(grid['cells'])} cells of {grid['cell_deg']} deg, "
            f"departure_offset_h={grid['departure_offset_h']}, levels {dict(sorted(heat_levels.items()))}"
        )
    if result["warnings"]:
        print("Warnings:", result["warnings"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
