"""Weather: the Open-Meteo client, its cache and our own weather budget.

One "series" is the hourly forecast of one lattice point:
    {"times": [unix seconds, hourly, ascending],
     "wind": [mph], "gust": [mph], "rain": [in], "showers": [in], "snow": [in]}
Any value can be None (Open-Meteo returns null when it has no data).

The weather request and the cache are explained in docs/risk-logic.md
section 5, the budget in README section 7. The hour pick lives in the pure
module hour_pick.py.
"""

import logging
import math
import time
from datetime import datetime, timezone

import requests
from django.conf import settings
from django.core.cache import cache

from planner.errors import RateLimited, UpstreamError
from planner.services import fake_weather
from planner.services.geo import unique_points

logger = logging.getLogger(__name__)

SECONDS_PER_DAY = 86400

# --- Open-Meteo request -------------------------------------------------------
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
FORECAST_DAYS = 10
# One past day too, so every series also has the hours just before today 00:00 UTC.
# Why: a plan that starts at 23:59:57 UTC can fetch its weather at 00:00:02, when
# Open-Meteo's "today" is already the next day. Without the past day, the first
# checkpoint and heatmap hour 0 (23:00, 23:59) would be "No data".
PAST_DAYS = 1
SERIES_HOURS = (PAST_DAYS + FORECAST_DAYS) * 24  # 264 hourly values, from yesterday 00:00 UTC
QUERY_PARAMS = {
    "hourly": "wind_speed_10m,wind_gusts_10m,rain,showers,snowfall",
    "wind_speed_unit": "mph",
    "precipitation_unit": "inch",
    "timezone": "UTC",
    "timeformat": "unixtime",
    "forecast_days": FORECAST_DAYS,
    "past_days": PAST_DAYS,
}
CHUNK_SIZE = 100  # points per GET (a URL of about 2-3 KB)
TIMEOUT_S = 20
RETRY_WAIT_S = 2  # wait this long after a 429, then retry once
RATE_LIMIT_RETRY_AFTER_S = 60  # what we tell the user after the second 429
CM_PER_INCH = 2.54

# --- Cache --------------------------------------------------------------------
CACHE_TTL_S = 3600

# --- Our own weather budget (under Open-Meteo's 600 / 5,000 / 10,000 limits) ----
# (name, window length in seconds, max points in one window)
BUDGET_WINDOWS = [
    ("minute", 60, 400),
    ("hour", 3600, 4000),
    ("day", 86400, 8000),
]

# One shared session: it keeps the HTTPS connection open between calls.
# gunicorn threads share it. That is fine here: its connection pool is
# thread-safe, and the only shared state that is not (the cookie jar) is
# never used, because Open-Meteo sets no cookies.
SESSION = requests.Session()


# =============================================================================
# Budget
# =============================================================================


def reserve_budget(n: int) -> None:
    """Reserve n weather points in our own per-minute, per-hour and per-day budget.

    Raises RateLimited (with the seconds until that window resets) if any window
    would go over its limit. Otherwise adds n to all three counters.
    The counters are not perfectly atomic across workers; for a demo that is fine.
    """
    if n <= 0:
        return
    now = time.time()

    # First check every window, so we never count a request that we then refuse.
    counters = []  # (key, points used so far, seconds until the window ends)
    for name, window_s, limit in BUDGET_WINDOWS:
        window_number = int(now // window_s)
        key = f"wxbudget:{name}:{window_number}"
        used = cache.get(key, 0)
        seconds_left = max(1, math.ceil(window_s - (now % window_s)))
        if used + n > limit:
            raise RateLimited(
                f"Weather service is busy. Try again in {seconds_left} s.",
                retry_after_s=seconds_left,
            )
        counters.append((key, used, seconds_left))

    # Then add n to every window. We always pass the timeout, so a counter lives
    # until its window ends. (We do not use cache.incr(): FileBasedCache.incr()
    # writes the value back with the default 1-hour timeout, so the day counter
    # would disappear after one idle hour.)
    for key, used, seconds_left in counters:
        cache.set(key, used + n, timeout=seconds_left)


# =============================================================================
# Open-Meteo client
# =============================================================================


def _cache_key(point: tuple[float, float], utc_date: str) -> str:
    lat, lon = point
    return f"om:{lat:.2f}:{lon:.2f}:{utc_date}"


def _series_from_result(result: dict) -> dict:
    """Turn one Open-Meteo result into our series shape (snow always in inches)."""
    hourly = result.get("hourly") if isinstance(result, dict) else None
    if not isinstance(hourly, dict) or not hourly.get("time"):
        raise UpstreamError("Weather service returned an unexpected response.")

    times = hourly["time"]
    missing = [None] * len(times)  # a missing variable means "no data", never 0

    snow = hourly.get("snowfall", missing)
    units = result.get("hourly_units") or {}
    # We ask for inches. A missing unit means inches; anything else is cm.
    snow_unit = units.get("snowfall", "inch")
    if snow_unit != "inch":
        logger.warning("Open-Meteo snowfall unit is %r, converting cm to inch", snow_unit)
        snow = [None if v is None else v / CM_PER_INCH for v in snow]

    return {
        "times": times,
        "wind": hourly.get("wind_speed_10m", missing),
        "gust": hourly.get("wind_gusts_10m", missing),
        "rain": hourly.get("rain", missing),
        "showers": hourly.get("showers", missing),
        "snow": snow,
    }


def _get_with_retry(params: dict) -> requests.Response:
    """GET Open-Meteo. On 429 wait RETRY_WAIT_S and retry once.

    Error messages never contain the URL.
    """
    for attempt in range(2):
        try:
            response = SESSION.get(FORECAST_URL, params=params, timeout=TIMEOUT_S)
        except requests.RequestException:
            raise UpstreamError("Weather service request failed (timeout or network error).") from None

        if response.status_code == 429:
            if attempt == 0:
                logger.warning("Open-Meteo returned 429, retrying in %s s", RETRY_WAIT_S)
                time.sleep(RETRY_WAIT_S)
                continue
            raise RateLimited(
                f"Weather service is busy. Try again in {RATE_LIMIT_RETRY_AFTER_S} s.",
                retry_after_s=RATE_LIMIT_RETRY_AFTER_S,
            )
        if response.status_code != 200:
            raise UpstreamError(f"Weather service returned HTTP {response.status_code}.")
        return response

    # Not reached: the loop always returns or raises.
    raise UpstreamError("Weather service request failed.")


def _fetch_chunk(points: list[tuple[float, float]]) -> list[dict]:
    """Fetch up to CHUNK_SIZE points in one GET. Returns one series per point, in order."""
    params = dict(QUERY_PARAMS)
    params["latitude"] = ",".join(f"{lat:.4f}" for lat, _ in points)
    params["longitude"] = ",".join(f"{lon:.4f}" for _, lon in points)

    response = _get_with_retry(params)
    try:
        data = response.json()
    except ValueError:
        raise UpstreamError("Weather service returned invalid JSON.") from None

    # One point gives a dict, several points give a list (in input order).
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or len(data) != len(points):
        raise UpstreamError("Weather service returned an unexpected number of results.")

    return [_series_from_result(result) for result in data]


def _series_start_unix() -> int:
    """Yesterday 00:00 UTC as unix seconds (the first hour of every series, see PAST_DAYS)."""
    now = int(time.time())
    today_start = now - now % SECONDS_PER_DAY
    return today_start - PAST_DAYS * SECONDS_PER_DAY


def get_series(points: list[tuple[float, float]]) -> dict[tuple[float, float], dict]:
    """Return {point: series} for every point (points are 0.25-degree lattice points).

    - FAKE_WEATHER=true: synthetic series, no HTTP, no budget.
    - Otherwise: use the cache first, then fetch only the missing points from
      Open-Meteo in chunks of 100, after reserving them in our budget.
    May raise RateLimited or UpstreamError.
    """
    points = unique_points(points)

    if settings.FAKE_WEATHER:
        start_unix = _series_start_unix()
        return {
            point: fake_weather.series(point[0], point[1], start_unix=start_unix, hours=SERIES_HOURS)
            for point in points
        }

    started = time.monotonic()
    utc_date = datetime.now(timezone.utc).date().isoformat()
    key_by_point = {point: _cache_key(point, utc_date) for point in points}
    cached = cache.get_many(list(key_by_point.values()))

    result: dict[tuple[float, float], dict] = {}
    missing: list[tuple[float, float]] = []
    for point in points:
        series = cached.get(key_by_point[point])
        if series is None:
            missing.append(point)
        else:
            result[point] = series

    if missing:
        # Check the budget BEFORE any HTTP call.
        reserve_budget(len(missing))
        for start in range(0, len(missing), CHUNK_SIZE):
            chunk = missing[start : start + CHUNK_SIZE]
            chunk_series = _fetch_chunk(chunk)
            to_cache = {}
            for point, series in zip(chunk, chunk_series):
                result[point] = series
                to_cache[key_by_point[point]] = series
            cache.set_many(to_cache, timeout=CACHE_TTL_S)

    logger.info(
        "Weather: %d points from cache, %d fetched, %.2f s",
        len(points) - len(missing),
        len(missing),
        time.monotonic() - started,
    )
    return result
