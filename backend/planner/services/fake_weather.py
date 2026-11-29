"""Synthetic weather for development (FAKE_WEATHER=true) and the sample plan.

Everything here is a smooth, deterministic function of latitude, longitude and
the absolute UTC hour. The same inputs always give the same numbers, so it
needs no network and uses no weather quota.

How it works:
- Each variable is a "wave" sin(a*lat + b*lon + time phase). The time phase
  repeats every 24 hours, so the weather moves across the map during the day.
- Strong weather only happens in a "pocket": the small part of a wave that is
  near its peak. Everywhere else the variable is calm (zero rain, zero snow).
- Snow only falls in the colder north, rain mostly in the warmer south.

On a Dallas to Denver trip this gives mostly Low and Moderate checkpoints,
with smaller High, Severe and No Travel pockets in every 24-hour period.
"""

import math

from .timeutil import SECONDS_PER_HOUR
HOURS_PER_DAY = 24

# Background wind (mph): it moves between 5 and 5 + 23 = 28 mph, so it is
# Low in most places and Moderate in some.
BASE_WIND_MIN_MPH = 5.0
BASE_WIND_RANGE_MPH = 23.0
# Extra wind inside a wind storm pocket (mph). The maximum is 5 + 23 + 32 = 60 mph.
STORM_WIND_MAX_MPH = 32.0
GUST_FACTOR = 1.4
GUST_EXTRA_MPH = 3.0

RAIN_MAX_IN_HR = 1.2  # just above the 1.00 in/hr No Travel limit
SNOW_MAX_IN_HR = 3.5  # just above the 3.0 in/hr No Travel limit
SHOWERS_SHARE = 0.3  # part of the rain that we report as "showers"

# A pocket starts where its wave is above POCKET_START (the top few percent of
# the wave). Inside the pocket the strength grows from 0 to 1 at the peak.
POCKET_START = 0.96

# Wave settings: (lat factor, lon factor, direction in time, phase shift).
# Different numbers make the pockets of each variable appear in different places.
BASE_WIND_WAVE = (0.9, 0.7, 1, 0.0)
STORM_WIND_WAVE = (1.3, -0.8, -1, 1.0)
RAIN_WAVE = (1.4, -0.6, 1, 2.0)
SNOW_WAVE = (1.7, 0.5, -1, 4.0)

# Snow fades in between these latitudes (south = no snow, north = full snow).
SNOW_START_LAT = 35.5
SNOW_FULL_LAT = 38.5
# In the cold north, rain is reduced to this share.
COLD_RAIN_SHARE = 0.3


def _wave01(lat: float, lon: float, hour: int, wave: tuple[float, float, int, float]) -> float:
    """A smooth wave between 0 and 1 that moves with time (one cycle per 24 hours)."""
    lat_factor, lon_factor, direction, shift = wave
    time_phase = direction * 2 * math.pi * (hour % HOURS_PER_DAY) / HOURS_PER_DAY
    return (1 + math.sin(lat_factor * lat + lon_factor * lon + time_phase + shift)) / 2


def _pocket(wave: float) -> float:
    """0 outside a pocket; inside it, a smooth bump that is 1.0 at the wave peak."""
    if wave <= POCKET_START:
        return 0.0
    share = (wave - POCKET_START) / (1 - POCKET_START)
    return share * share


def _cold_share(lat: float) -> float:
    """0.0 in the warm south, 1.0 in the cold north, a straight line in between."""
    share = (lat - SNOW_START_LAT) / (SNOW_FULL_LAT - SNOW_START_LAT)
    return min(1.0, max(0.0, share))


def values_at(lat: float, lon: float, hour: int) -> tuple[float, float, float, float, float]:
    """Return (wind, gust, rain, showers, snow) for one point and one absolute UTC hour.

    hour = unix seconds // 3600. Wind and gust are mph; rain, showers and snow are in/hr.
    """
    base = _wave01(lat, lon, hour, BASE_WIND_WAVE)
    storm = _pocket(_wave01(lat, lon, hour, STORM_WIND_WAVE))
    wind = BASE_WIND_MIN_MPH + BASE_WIND_RANGE_MPH * base + STORM_WIND_MAX_MPH * storm
    gust = wind * GUST_FACTOR + GUST_EXTRA_MPH

    cold = _cold_share(lat)
    rain_wave = _pocket(_wave01(lat, lon, hour, RAIN_WAVE))
    rain_total = RAIN_MAX_IN_HR * rain_wave * (1 - (1 - COLD_RAIN_SHARE) * cold)
    rain = rain_total * (1 - SHOWERS_SHARE)
    showers = rain_total * SHOWERS_SHARE

    snow_wave = _pocket(_wave01(lat, lon, hour, SNOW_WAVE))
    snow = SNOW_MAX_IN_HR * snow_wave * cold

    return round(wind, 1), round(gust, 1), round(rain, 3), round(showers, 3), round(snow, 3)


def series(lat: float, lon: float, start_unix: int, hours: int = 240) -> dict:
    """Return an hourly series in the same shape as the real weather client.

    Shape: {"times": [...], "wind": [...], "gust": [...], "rain": [...], "showers": [...], "snow": [...]}
    The first time is start_unix floored to the hour. Times go up by one hour.
    """
    first_hour = int(start_unix) // SECONDS_PER_HOUR
    result: dict = {"times": [], "wind": [], "gust": [], "rain": [], "showers": [], "snow": []}
    for offset in range(hours):
        hour = first_hour + offset
        wind, gust, rain, showers, snow = values_at(lat, lon, hour)
        result["times"].append(hour * SECONDS_PER_HOUR)
        result["wind"].append(wind)
        result["gust"].append(gust)
        result["rain"].append(rain)
        result["showers"].append(showers)
        result["snow"].append(snow)
    return result
