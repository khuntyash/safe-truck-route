"""Day-1 smoke test for the Open-Meteo Forecast API (no key needed).

It answers two questions we had before building the weather client:
- Is hourly_units.snowfall "inch" when precipitation_unit=inch?
- Does one GET with 100 points work, and how long is the URL?

It also saves a real 3-point response as a test fixture.

Run from the repo root (Git Bash):
    .venv/Scripts/python scripts/smoke_openmeteo.py
"""

import json
from datetime import datetime, timezone
from pathlib import Path

import requests

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
TIMEOUT_S = 20

# The same query parameters that backend/planner/services/weather.py uses.
BASE_PARAMS = {
    "hourly": "wind_speed_10m,wind_gusts_10m,rain,showers,snowfall",
    "wind_speed_unit": "mph",
    "precipitation_unit": "inch",
    "timezone": "UTC",
    "timeformat": "unixtime",
    "forecast_days": 10,
    "past_days": 1,
}

THREE_POINTS = [
    ("Dallas", 32.7767, -96.7970),
    ("Amarillo", 35.2220, -101.8313),
    ("Denver", 39.7392, -104.9903),
]

REPO_DIR = Path(__file__).resolve().parent.parent
FIXTURE_PATH = REPO_DIR / "backend" / "planner" / "tests" / "fixtures" / "openmeteo_3points.json"

# 10 x 10 grid, 0.25 degree spacing: lat 37.00..39.25, lon -100.00..-97.75
GRID_SIZE = 10
GRID_STEP_DEG = 0.25
GRID_START_LAT = 37.00
GRID_START_LON = -100.00


def params_for(points: list[tuple[float, float]]) -> dict:
    """Build the query parameters with comma-separated latitude and longitude."""
    params = dict(BASE_PARAMS)
    params["latitude"] = ",".join(f"{lat:.4f}" for lat, _ in points)
    params["longitude"] = ",".join(f"{lon:.4f}" for _, lon in points)
    return params


def three_point_check(session: requests.Session) -> None:
    print("=== 3 points: Dallas, Amarillo, Denver ===")
    points = [(lat, lon) for _, lat, lon in THREE_POINTS]
    response = session.get(FORECAST_URL, params=params_for(points), timeout=TIMEOUT_S)
    print("HTTP status:", response.status_code)
    if response.status_code != 200:
        print("Error body:", response.text[:300])
        return

    data = response.json()
    print("Response type:", "list" if isinstance(data, list) else "dict")
    results = data if isinstance(data, list) else [data]
    print("Number of results:", len(results))

    first = results[0]
    print("hourly_units:", first.get("hourly_units"))
    times = first["hourly"]["time"]
    print("Number of hourly values:", len(times))
    first_time = datetime.fromtimestamp(times[0], tz=timezone.utc)
    print("First time (UTC):", first_time.isoformat())
    for (name, _, _), result in zip(THREE_POINTS, results):
        print(f"  {name}: returned lat={result.get('latitude')}, lon={result.get('longitude')}")

    FIXTURE_PATH.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE_PATH.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print("Saved fixture:", FIXTURE_PATH.relative_to(REPO_DIR))


def hundred_point_check(session: requests.Session) -> None:
    print()
    print("=== 100 points: 10 x 10 grid ===")
    points = []
    for row in range(GRID_SIZE):
        for col in range(GRID_SIZE):
            lat = GRID_START_LAT + row * GRID_STEP_DEG
            lon = GRID_START_LON + col * GRID_STEP_DEG
            points.append((lat, lon))

    request = requests.Request("GET", FORECAST_URL, params=params_for(points)).prepare()
    print("URL length:", len(request.url))
    response = session.send(request, timeout=TIMEOUT_S)
    print("HTTP status:", response.status_code)
    if response.status_code != 200:
        print("Error body:", response.text[:300])
        return
    data = response.json()
    count = len(data) if isinstance(data, list) else 1
    print("Number of results:", count)


def main() -> None:
    with requests.Session() as session:
        three_point_check(session)
        hundred_point_check(session)


if __name__ == "__main__":
    main()
