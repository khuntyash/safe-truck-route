"""Tests for planner/services/fake_weather.py (synthetic weather for dev mode)."""

from collections import Counter
from datetime import datetime, timezone

import pytest

from planner.services import fake_weather, weather
from planner.services.geo import snap
from planner.services.hour_pick import pick_values
from planner.services.risk import Level, classify

DALLAS = (32.78, -96.80)
DENVER = (39.74, -104.99)
CORRIDOR_STEPS = 40
HOURS_TO_CHECK = 49  # hours 0..48
LIGHT_LOAD_LB = 20000  # no load rule applies, so we see the plain weather levels
FIXED_START = 1_798_761_600  # 2027-01-01 00:00 UTC


def corridor_points() -> list[tuple[float, float]]:
    """Points on the straight line Dallas -> Denver, snapped to the 0.25 lattice like real checkpoints."""
    points = []
    for step in range(CORRIDOR_STEPS + 1):
        share = step / CORRIDOR_STEPS
        lat = DALLAS[0] + (DENVER[0] - DALLAS[0]) * share
        lon = DALLAS[1] + (DENVER[1] - DALLAS[1]) * share
        points.append(snap(lat, lon))
    return points


def level_counts(start_unix: int) -> Counter:
    """Count the risk levels on the corridor for hours 0..48 after start_unix."""
    counts: Counter = Counter()
    for lat, lon in corridor_points():
        series = fake_weather.series(lat, lon, start_unix, hours=HOURS_TO_CHECK)
        for h in range(HOURS_TO_CHECK):
            rain = series["rain"][h] + series["showers"][h]
            result = classify(series["wind"][h], rain, series["snow"][h], LIGHT_LOAD_LB)
            counts[result.level] += 1
    return counts


def today_start_unix() -> int:
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(today.timestamp())


def test_same_inputs_give_the_same_series():
    first = fake_weather.series(35.25, -101.75, FIXED_START)
    second = fake_weather.series(35.25, -101.75, FIXED_START)
    assert first == second


def test_series_shape():
    series = fake_weather.series(35.25, -101.75, FIXED_START + 1234)  # start is floored to the hour
    assert set(series.keys()) == {"times", "wind", "gust", "rain", "showers", "snow"}
    for values in series.values():
        assert len(values) == 240
    assert series["times"][0] == FIXED_START
    for i in range(1, 240):
        assert series["times"][i] - series["times"][i - 1] == 3600


def test_same_hour_gives_same_values_for_any_start():
    """The value depends on the absolute hour, not on where the series starts."""
    from_midnight = fake_weather.series(38.0, -103.0, FIXED_START, hours=48)
    from_noon = fake_weather.series(38.0, -103.0, FIXED_START + 12 * 3600, hours=36)
    for key in from_midnight:
        assert from_midnight[key][12:48] == from_noon[key][0:36]


def test_values_stay_in_realistic_ranges():
    for lat, lon in corridor_points():
        series = fake_weather.series(lat, lon, FIXED_START, hours=48)
        for h in range(48):
            assert 0 <= series["wind"][h] <= 60.0
            assert series["gust"][h] >= series["wind"][h]
            assert 0 <= series["rain"][h] + series["showers"][h] <= 1.2 + 0.001
            assert 0 <= series["snow"][h] <= 3.5


def test_no_snow_in_the_warm_south():
    series = fake_weather.series(32.75, -96.75, FIXED_START, hours=48)  # Dallas
    assert max(series["snow"]) == 0.0


@pytest.mark.parametrize("start_unix", [FIXED_START, today_start_unix()])
def test_all_five_levels_appear_on_the_corridor_within_48_hours(start_unix):
    counts = level_counts(start_unix)
    for level in Level:
        assert counts[level] > 0, f"{level.name} never appears"


def test_mostly_low_and_moderate_with_small_bad_pockets():
    counts = level_counts(FIXED_START)
    total = sum(counts.values())
    assert (counts[Level.LOW] + counts[Level.MODERATE]) / total > 0.7
    for level in (Level.HIGH, Level.SEVERE, Level.NO_TRAVEL):
        assert counts[level] / total < 0.10


def test_fake_series_works_with_pick_values():
    series = fake_weather.series(35.25, -101.75, FIXED_START)
    picked = pick_values(series, FIXED_START + 5 * 3600 + 600)
    assert picked is not None
    wind, gust, rain, snow = picked
    assert gust is not None
