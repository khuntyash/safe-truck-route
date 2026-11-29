"""Hour pick: the weather of one lattice point at the truck's ETA.

Pure Python, no Django. Rules: docs/risk-logic.md section 5.
weather.py, heatmap.py and plan.py all use pick_values() from here.

One "series" is the hourly forecast of one lattice point:
    {"times": [unix seconds, hourly, ascending],
     "wind": [mph], "gust": [mph], "rain": [in], "showers": [in], "snow": [in]}
Any value can be None (Open-Meteo returns null when it has no data).

Why Decimal: risk.classify() rounds half up before it classifies (docs/risk-logic.md section 4).
That only works if the value we give it has no binary float noise. In floats,
15.1 + (34.8 - 15.1) * 0.5 is 24.949999999999996 (rounds to 24.9, Low), but the
true value is 24.95 (rounds to 25.0, Moderate). Decimal keeps 24.95 exact.
"""

from decimal import Decimal

from .timeutil import SECONDS_PER_HOUR


def _hour_index(times: list, hour_unix: int) -> int | None:
    """Return the list index of hour_unix in times, or None if it is not there."""
    if not times:
        return None
    # Fast path: the series is hourly, so the index is simple arithmetic.
    idx = (hour_unix - int(times[0])) // SECONDS_PER_HOUR
    if 0 <= idx < len(times) and times[idx] == hour_unix:
        return idx
    # Slow path, in case the series is not perfectly regular.
    for i, t in enumerate(times):
        if t == hour_unix:
            return i
    return None


def _value(values: list | None, idx: int):
    """Return values[idx], or None when the list is missing or too short."""
    if values is None or idx >= len(values):
        return None
    return values[idx]


def _interpolate(values: list | None, i_floor: int, i_ceil: int, offset_s: int | float) -> float | None:
    """Straight line between the floor hour and the ceil hour. None if a value is missing.

    offset_s is the number of seconds after the floor hour (0 up to 3600).
    We multiply before we divide, so an exact result like 24.95 stays exact.
    """
    v_floor = _value(values, i_floor)
    v_ceil = _value(values, i_ceil)
    if v_floor is None or v_ceil is None:
        return None
    start = Decimal(str(v_floor))
    end = Decimal(str(v_ceil))
    value = start + (end - start) * Decimal(str(offset_s)) / SECONDS_PER_HOUR
    return float(value)


def _add(a: float, b: float) -> float:
    """a + b without float noise (0.009 + 0.086 gives 0.095, not 0.09499999999999999)."""
    return float(Decimal(str(a)) + Decimal(str(b)))


def pick_values(series: dict, eta_unix: int | float) -> tuple[float, float | None, float, float] | None:
    """Pick the weather for a truck that is at this point at eta_unix.

    Returns (wind_mph, gust_mph, rain_in_hr, snow_in_hr), or None when data is missing.
    - Rain (rain + showers) and snow use the ceil hour: the value labelled 14:00
      covers 13:00-14:00, so a truck at 13:20 is inside that hour.
    - Wind and gust are instant values, so we draw a straight line between the
      floor hour and the ceil hour.
    - An ETA exactly on the hour uses that hour only.
    - The values are raw (not rounded). risk.classify() does the rounding.
    - Gust is only for display, so a missing gust gives gust None, not None overall.
    """
    times = series.get("times") or []
    h_floor = int(eta_unix // SECONDS_PER_HOUR) * SECONDS_PER_HOUR
    if eta_unix == h_floor:
        h_ceil = h_floor
    else:
        h_ceil = h_floor + SECONDS_PER_HOUR

    i_floor = _hour_index(times, h_floor)
    i_ceil = _hour_index(times, h_ceil)
    if i_floor is None or i_ceil is None:
        return None

    offset_s = eta_unix - h_floor
    wind = _interpolate(series.get("wind"), i_floor, i_ceil, offset_s)
    gust = _interpolate(series.get("gust"), i_floor, i_ceil, offset_s)
    rain = _value(series.get("rain"), i_ceil)
    showers = _value(series.get("showers"), i_ceil)
    snow = _value(series.get("snow"), i_ceil)

    if wind is None or rain is None or showers is None or snow is None:
        return None
    return wind, gust, _add(rain, showers), snow
