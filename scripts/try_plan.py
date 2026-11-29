"""Post a plan to the local or hosted app and print a short summary.

It geocodes the origin and destination through the app's own /api/geocode/
(top result), then calls /api/plan/. Use it to check the app by hand and to
pre-warm the cache before a demo.

If the app answers 409 WEATHER_NEEDED (its shared weather quota is used up),
this script does the browser's job: it downloads the forecast from Open-Meteo
itself (from your computer) and sends the same plan again with "weather".

Examples (Git Bash, from the repo root):
    .venv/Scripts/python scripts/try_plan.py
    .venv/Scripts/python scripts/try_plan.py --origin "Chicago, IL" --dest "Minneapolis, MN" --interval 10
    .venv/Scripts/python scripts/try_plan.py --base-url https://<your-app>.onrender.com
"""

import argparse
import json
import math
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

GEOCODE_TIMEOUT_S = 90  # the free server can take about 60 s to wake up
PLAN_TIMEOUT_S = 90

# Browser weather fallback (the same rules as frontend/src/browserWeather.ts).
OPEN_METEO_TIMEOUT_S = 20
SECONDS_PER_HOUR = 3600
CM_PER_INCH = 2.54
MAX_WEATHER_VALUE = 500  # the server refuses values outside 0..500
# (name in our "weather" payload, name in Open-Meteo's "hourly" object)
WEATHER_VARIABLES = (
    ("wind", "wind_speed_10m"),
    ("gust", "wind_gusts_10m"),
    ("rain", "rain"),
    ("showers", "showers"),
    ("snow", "snowfall"),
)


class WeatherDownloadError(Exception):
    """Open-Meteo did not give us the forecast."""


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


# ---------------------------------------------------------------------------
# Browser weather fallback: do what the browser does after 409 WEATHER_NEEDED
# ---------------------------------------------------------------------------


def clean_value(value, divide_by: float = 1) -> float | None:
    """A weather value as Open-Meteo sent it (divided by divide_by), or None when we cannot use it.

    It is NOT rounded: the server adds rain + showers and rounds only after
    that (docs/risk-logic.md section 4), so rounding here could change a risk level.
    A value that is not a number, or is outside 0..500, becomes None ("no data"),
    because the server refuses the whole forecast when one value is like that.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if divide_by != 1:
        value = value / divide_by
    if not 0 <= value <= MAX_WEATHER_VALUE:
        return None
    return value


def slice_hours(times: list, values: list, start_unix: int, hours: int, divide_by: float = 1) -> list:
    """The values for the hours start_unix, start_unix + 1 h, ... (`hours` values).

    Each hour is found by its time in Open-Meteo's "time" list. An hour that
    is not there gives None. Each value goes through clean_value(value, divide_by).
    """
    value_by_time = {}
    for moment, value in zip(times, values):
        value_by_time[int(moment)] = value
    result = []
    for i in range(hours):
        result.append(clean_value(value_by_time.get(start_unix + i * SECONDS_PER_HOUR), divide_by))
    return result


def point_weather(result: dict, start_unix: int, hours: int) -> dict:
    """One Open-Meteo result -> {"wind": [...], "gust": [...], "rain", "showers", "snow"}.

    Snow is converted from cm to inches when hourly_units.snowfall is not "inch".
    """
    hourly = result.get("hourly") or {}
    times = hourly.get("time") or []
    units = result.get("hourly_units") or {}
    snow_in_cm = units.get("snowfall", "inch") != "inch"

    weather = {}
    for name, open_meteo_name in WEATHER_VARIABLES:
        values = hourly.get(open_meteo_name)
        if values is None:
            values = [None] * len(times)
        divide_by = CM_PER_INCH if name == "snow" and snow_in_cm else 1
        weather[name] = slice_hours(times, values, start_unix, hours, divide_by)
    return weather


def weather_payload(weather_request: dict, results: list[dict]) -> dict:
    """The "weather" field of the second plan request, from one result per point (in order)."""
    start_unix = weather_request["start_unix"]
    hours = weather_request["hours"]
    payload = {"start_unix": start_unix, "hours": hours, "points": weather_request["points"]}
    for name, _open_meteo_name in WEATHER_VARIABLES:
        payload[name] = []
    for result in results:
        values = point_weather(result, start_unix, hours)
        for name, _open_meteo_name in WEATHER_VARIABLES:
            payload[name].append(values[name])
    return payload


def download_weather(weather_request: dict) -> dict:
    """Download the forecast the server asked for, chunk by chunk, and build the payload."""
    open_meteo = weather_request["open_meteo"]
    points = weather_request["points"]
    chunk_size = open_meteo["chunk_size"]
    results = []
    for start in range(0, len(points), chunk_size):
        chunk = points[start : start + chunk_size]
        params = dict(open_meteo["params"])
        params["latitude"] = ",".join(f"{lat:.4f}" for lat, _lon in chunk)
        params["longitude"] = ",".join(f"{lon:.4f}" for _lat, lon in chunk)
        # An Open-Meteo problem must not look like a problem of the app (main()
        # prints "Could not reach <app>" for requests errors), so we turn it into
        # a WeatherDownloadError. A bad JSON answer is a RequestException too.
        try:
            response = requests.get(open_meteo["url"], params=params, timeout=OPEN_METEO_TIMEOUT_S)
            if response.status_code == 429:
                raise WeatherDownloadError("Open-Meteo limit is used up for your network too (HTTP 429).")
            if response.status_code != 200:
                raise WeatherDownloadError(f"Open-Meteo returned HTTP {response.status_code}.")
            data = response.json()
        except requests.RequestException as error:
            raise WeatherDownloadError(f"Could not reach Open-Meteo: {type(error).__name__}") from None
        if isinstance(data, dict):  # one point gives one object, several give a list
            data = [data]
        if len(data) != len(chunk):
            raise WeatherDownloadError("Open-Meteo returned an unexpected number of results.")
        results.extend(data)
    return weather_payload(weather_request, results)


def weather_request_of(response) -> dict | None:
    """The weather_request of a 409 WEATHER_NEEDED answer, or None for any other answer."""
    if response.status_code != 409:
        return None
    try:
        error = response.json().get("error") or {}
    except ValueError:
        return None
    if error.get("code") != "WEATHER_NEEDED":
        return None
    return error.get("weather_request")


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
    print(f"Weather source: {body.get('weather_source', 'server')}")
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
        weather_request = weather_request_of(response)
        if weather_request is not None:
            print(
                "Server asked for the weather (409 WEATHER_NEEDED): "
                f"{len(weather_request['points'])} points, {weather_request['hours']} hours"
            )
            body["weather"] = download_weather(weather_request)
            print("Weather: fetched by this script (server asked for it)")
            response = requests.post(f"{base_url}/api/plan/", json=body, timeout=PLAN_TIMEOUT_S)
        elapsed = time.monotonic() - started
    except requests.RequestException as error:
        print(f"Could not reach {base_url}: {type(error).__name__}")
        return 1
    except WeatherDownloadError as error:
        print(f"Weather download failed: {error}")
        return 1

    print(f"POST /api/plan/ -> HTTP {response.status_code} in {elapsed:.1f} s")
    if response.status_code != 200:
        print_error(response)
        return 1
    print_summary(response.json())
    return 0


if __name__ == "__main__":
    sys.exit(main())
