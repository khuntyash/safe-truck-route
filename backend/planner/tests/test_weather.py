"""Tests for planner/services/weather.py: hour pick, Open-Meteo client, cache, budget.

No network: the shared requests session is replaced by a fake one.
"""

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests
from django.core.cache import cache
from django.core.cache.backends.filebased import FileBasedCache
from django.test import override_settings

from planner.errors import RateLimited, UpstreamError
from planner.services import weather
from planner.services.hour_pick import pick_values
from planner.services.risk import Level, classify

FIXTURE_DIR = Path(__file__).parent / "fixtures"
HOUR = 3600
T0 = 1_795_910_400  # an exact hour (2026-11-29 00:00 UTC)


# -----------------------------------------------------------------------------
# Fakes
# -----------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None, bad_json: bool = False):
        self.status_code = status_code
        self._payload = payload
        self._bad_json = bad_json

    def json(self):
        if self._bad_json:
            raise ValueError("not JSON")
        return self._payload


class FakeSession:
    """Records every GET. `reply` is a function (params) -> FakeResponse, or an exception to raise."""

    def __init__(self, reply=None):
        self.calls: list[dict] = []
        self.reply = reply

    def get(self, url, params=None, timeout=None):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        if isinstance(self.reply, Exception):
            raise self.reply
        if callable(self.reply):
            return self.reply(params)
        raise AssertionError("This test should not make an HTTP call.")

    def points_per_call(self) -> list[int]:
        return [len(call["params"]["latitude"].split(",")) for call in self.calls]


class FakeTime:
    """Replaces the `time` module inside weather.py only."""

    def __init__(self, now: float):
        self.now = now
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)


def open_meteo_result(n_hours: int = 3, snow_unit: str = "inch", snow=None) -> dict:
    """One Open-Meteo result (the JSON for one point)."""
    return {
        "latitude": 32.75,
        "longitude": -96.75,
        "hourly_units": {
            "time": "unixtime",
            "wind_speed_10m": "mp/h",
            "wind_gusts_10m": "mp/h",
            "rain": "inch",
            "showers": "inch",
            "snowfall": snow_unit,
        },
        "hourly": {
            "time": [T0 + i * HOUR for i in range(n_hours)],
            "wind_speed_10m": [10.0] * n_hours,
            "wind_gusts_10m": [15.0] * n_hours,
            "rain": [0.0] * n_hours,
            "showers": [0.0] * n_hours,
            "snowfall": snow if snow is not None else [0.0] * n_hours,
        },
    }


def reply_with_one_result_per_point(params) -> FakeResponse:
    """A fake Open-Meteo: a list with one result for each requested point."""
    count = len(params["latitude"].split(","))
    payload = [open_meteo_result() for _ in range(count)]
    if count == 1:
        payload = payload[0]  # the real API returns a dict for one point
    return FakeResponse(200, payload)


def grid_points(count: int) -> list[tuple[float, float]]:
    """`count` different lattice points."""
    points = []
    for i in range(count):
        points.append((30.0 + (i // 20) * 0.25, -100.0 + (i % 20) * 0.25))
    return points


@pytest.fixture(autouse=True)
def no_real_http(monkeypatch):
    """Every test starts with a session that fails if it is used."""
    session = FakeSession()
    monkeypatch.setattr(weather, "SESSION", session)
    return session


@pytest.fixture
def fake_time(monkeypatch):
    # 1_800_000_000 is an exact hour (a multiple of 3600), so this clock is
    # 30.5 s into a minute and into an hour: the minute window resets in 29.5 s.
    clock = FakeTime(1_800_000_030.5)
    monkeypatch.setattr(weather, "time", clock)
    return clock


def three_hour_series() -> dict:
    """The H1-H3 series from docs/risk-logic.md section 14."""
    return {
        "times": [T0, T0 + HOUR, T0 + 2 * HOUR],
        "wind": [10.0, 20.0, 30.0],
        "gust": [15.0, 25.0, 35.0],
        "rain": [0.0, 0.2, 0.4],
        "showers": [0.0, 0.05, 0.0],
        "snow": [0.0, 0.0, 0.0],
    }


# -----------------------------------------------------------------------------
# Hour pick (docs/risk-logic.md sections 5 and 14)
# -----------------------------------------------------------------------------


def test_h1_twenty_minutes_after_the_hour():
    wind, gust, rain, snow = pick_values(three_hour_series(), T0 + 20 * 60)
    assert wind == pytest.approx(13.333, abs=1e-3)  # 10 + (20 - 10) * 1/3
    assert gust == pytest.approx(18.333, abs=1e-3)
    assert rain == pytest.approx(0.25)  # rain 0.2 + showers 0.05 from T0+1h (the ceil hour)
    assert snow == 0.0
    result = classify(wind, rain, snow, 20000)
    assert result.wind_mph == 13.3
    assert result.rain_level == Level.HIGH


def test_h2_eta_exactly_on_the_hour():
    wind, gust, rain, snow = pick_values(three_hour_series(), T0 + HOUR)
    assert wind == pytest.approx(20.0)
    assert gust == pytest.approx(25.0)
    assert rain == pytest.approx(0.25)
    assert snow == 0.0


def test_h3_eta_after_the_series_is_no_data():
    assert pick_values(three_hour_series(), T0 + 3 * HOUR) is None


def test_eta_on_the_hour_needs_only_that_hour():
    series = three_hour_series()
    series["wind"][0] = None  # floor of any ETA inside the first hour
    series["rain"][2] = None
    assert pick_values(series, T0 + HOUR) == pytest.approx((20.0, 25.0, 0.25, 0.0))


def test_eta_inside_the_last_hour_has_no_ceil_hour():
    assert pick_values(three_hour_series(), T0 + 2 * HOUR + 60) is None


def test_eta_before_the_series_is_no_data():
    assert pick_values(three_hour_series(), T0 - 60) is None


def test_float_eta_works():
    wind, _, rain, _ = pick_values(three_hour_series(), float(T0 + HOUR + 1800))
    assert wind == pytest.approx(25.0)
    assert rain == pytest.approx(0.4)  # ceil hour T0+2h


@pytest.mark.parametrize(
    "variable, index",
    [
        ("showers", 1),  # ceil hour of the ETA below
        ("rain", 1),
        ("snow", 1),
        ("wind", 0),  # floor hour
        ("wind", 1),  # ceil hour
    ],
)
def test_any_needed_none_value_is_no_data(variable, index):
    series = three_hour_series()
    series[variable][index] = None
    assert pick_values(series, T0 + 20 * 60) is None


def test_a_none_value_in_an_unused_hour_is_fine():
    series = three_hour_series()
    series["showers"][0] = None  # rain uses the ceil hour (index 1), not index 0
    assert pick_values(series, T0 + 20 * 60) is not None


def test_missing_gust_does_not_make_the_result_none():
    series = three_hour_series()
    series["gust"] = [None, None, None]
    wind, gust, rain, snow = pick_values(series, T0 + 20 * 60)
    assert gust is None
    assert wind == pytest.approx(13.333, abs=1e-3)


def test_series_with_a_gap_uses_the_slow_lookup():
    series = {
        "times": [T0, T0 + 2 * HOUR, T0 + 3 * HOUR],  # T0+1h is missing
        "wind": [10.0, 30.0, 40.0],
        "gust": [None, None, None],
        "rain": [0.0, 0.1, 0.3],
        "showers": [0.0, 0.0, 0.0],
        "snow": [0.0, 0.5, 0.0],
    }
    wind, _, rain, snow = pick_values(series, T0 + 2 * HOUR + 1800)
    assert wind == pytest.approx(35.0)
    assert rain == pytest.approx(0.3)
    assert snow == 0.0
    # The ceil hour T0+1h is missing, so this ETA has no data.
    assert pick_values(series, T0 + 600) is None


def test_empty_series_is_no_data():
    assert pick_values({"times": [], "wind": [], "gust": [], "rain": [], "showers": [], "snow": []}, T0) is None


def two_hour_series(wind, rain=(0.0, 0.0), showers=(0.0, 0.0)) -> dict:
    return {
        "times": [T0, T0 + HOUR],
        "wind": list(wind),
        "gust": [None, None],
        "rain": list(rain),
        "showers": list(showers),
        "snow": [0.0, 0.0],
    }


@pytest.mark.parametrize(
    "wind, offset_s, expected_mph, expected_level",
    [
        ((15.1, 34.8), 1800, 25.0, Level.MODERATE),  # exact value 24.95 (float math gives 24.949999999999996)
        ((16.4, 34.4), 1710, 25.0, Level.MODERATE),  # exact value 24.95
        ((15.4, 25.4), 3438, 25.0, Level.MODERATE),  # exact value 24.95
        ((24.9, 45.0), 1800, 35.0, Level.HIGH),  # exact value 34.95
    ],
)
def test_interpolated_wind_keeps_half_up_rounding_at_thresholds(wind, offset_s, expected_mph, expected_level):
    """docs/risk-logic.md section 4: an exact 24.95 must round to 25.0 (Moderate), with no float noise."""
    picked_wind, _, rain, snow = pick_values(two_hour_series(wind), T0 + offset_s)
    result = classify(picked_wind, rain, snow, 20000)
    assert result.wind_mph == expected_mph
    assert result.wind_level == expected_level


def test_rain_plus_showers_has_no_float_noise():
    """0.009 + 0.086 is exactly 0.095, which rounds half up to 0.10 (Moderate)."""
    series = two_hour_series((10.0, 10.0), rain=(0.0, 0.009), showers=(0.0, 0.086))
    _, _, rain, _ = pick_values(series, T0 + HOUR)
    assert rain == 0.095
    result = classify(10.0, rain, 0.0, 20000)
    assert result.rain_in_hr == 0.1
    assert result.rain_level == Level.MODERATE


# -----------------------------------------------------------------------------
# Parsing Open-Meteo responses
# -----------------------------------------------------------------------------


def test_real_fixture_is_parsed(no_real_http):
    payload = json.loads((FIXTURE_DIR / "openmeteo_3points.json").read_text(encoding="utf-8"))
    no_real_http.reply = lambda params: FakeResponse(200, payload)
    points = [(32.75, -96.75), (35.25, -101.75), (39.75, -105.0)]

    result = weather.get_series(points)

    assert list(result.keys()) == points
    assert len(no_real_http.calls) == 1
    for point, raw in zip(points, payload):
        series = result[point]
        assert len(series["times"]) == len(raw["hourly"]["time"])
        assert series["times"] == raw["hourly"]["time"]
        assert series["times"][1] - series["times"][0] == HOUR
        assert series["times"][0] % 86400 == 0  # starts at 00:00 UTC
        assert series["wind"] == raw["hourly"]["wind_speed_10m"]
        assert series["snow"] == raw["hourly"]["snowfall"]  # the fixture unit is already inch
        picked = pick_values(series, series["times"][10] + 1200)
        assert picked is not None
        wind, gust, rain, snow = picked
        assert 0 <= wind < 100
        assert rain >= 0 and snow >= 0


def test_request_uses_the_exact_query_parameters(no_real_http):
    no_real_http.reply = reply_with_one_result_per_point
    weather.get_series([(32.75, -96.75), (33.0, -97.0)])

    call = no_real_http.calls[0]
    assert call["url"] == "https://api.open-meteo.com/v1/forecast"
    assert call["timeout"] == 20
    params = call["params"]
    assert params["latitude"] == "32.7500,33.0000"
    assert params["longitude"] == "-96.7500,-97.0000"
    assert params["hourly"] == "wind_speed_10m,wind_gusts_10m,rain,showers,snowfall"
    assert params["wind_speed_unit"] == "mph"
    assert params["precipitation_unit"] == "inch"
    assert params["timezone"] == "UTC"
    assert params["timeformat"] == "unixtime"
    assert params["forecast_days"] == 10
    assert params["past_days"] == 1  # the series also covers the hours before today 00:00 UTC


def test_dict_response_for_one_point_is_wrapped_in_a_list(no_real_http):
    no_real_http.reply = lambda params: FakeResponse(200, open_meteo_result())
    result = weather.get_series([(32.75, -96.75)])
    assert result[(32.75, -96.75)]["wind"] == [10.0, 10.0, 10.0]


def test_list_response_maps_results_in_input_order(no_real_http):
    first = open_meteo_result()
    second = open_meteo_result()
    second["hourly"]["wind_speed_10m"] = [40.0, 40.0, 40.0]
    no_real_http.reply = lambda params: FakeResponse(200, [first, second])

    result = weather.get_series([(32.75, -96.75), (39.75, -105.0)])

    assert result[(32.75, -96.75)]["wind"] == [10.0, 10.0, 10.0]
    assert result[(39.75, -105.0)]["wind"] == [40.0, 40.0, 40.0]


def test_snowfall_in_cm_is_converted_to_inch(no_real_http):
    payload = open_meteo_result(snow_unit="cm", snow=[2.54, 5.08, None])
    no_real_http.reply = lambda params: FakeResponse(200, payload)
    snow = weather.get_series([(39.75, -105.0)])[(39.75, -105.0)]["snow"]
    assert snow[0] == pytest.approx(1.0)
    assert snow[1] == pytest.approx(2.0)
    assert snow[2] is None


def test_snowfall_in_inch_is_not_changed(no_real_http):
    payload = open_meteo_result(snow_unit="inch", snow=[1.5, 0.0, 0.25])
    no_real_http.reply = lambda params: FakeResponse(200, payload)
    snow = weather.get_series([(39.75, -105.0)])[(39.75, -105.0)]["snow"]
    assert snow == [1.5, 0.0, 0.25]


def test_null_values_stay_none(no_real_http):
    payload = open_meteo_result()
    payload["hourly"]["showers"] = [0.0, None, 0.0]
    no_real_http.reply = lambda params: FakeResponse(200, payload)
    series = weather.get_series([(32.75, -96.75)])[(32.75, -96.75)]
    assert series["showers"][1] is None
    assert pick_values(series, T0 + 600) is None


def test_wrong_number_of_results_is_an_upstream_error(no_real_http):
    no_real_http.reply = lambda params: FakeResponse(200, [open_meteo_result()])
    with pytest.raises(UpstreamError):
        weather.get_series([(32.75, -96.75), (33.0, -97.0)])


def test_result_without_hourly_data_is_an_upstream_error(no_real_http):
    no_real_http.reply = lambda params: FakeResponse(200, {"error": True, "reason": "x"})
    with pytest.raises(UpstreamError):
        weather.get_series([(32.75, -96.75)])


# -----------------------------------------------------------------------------
# Batching, de-duplication and cache
# -----------------------------------------------------------------------------


def test_250_missing_points_make_3_calls_of_100_100_50(no_real_http):
    no_real_http.reply = reply_with_one_result_per_point
    points = grid_points(250)

    result = weather.get_series(points)

    assert no_real_http.points_per_call() == [100, 100, 50]
    assert len(result) == 250
    assert set(result.keys()) == set(points)


def test_second_call_for_the_same_points_makes_zero_http_calls(no_real_http):
    no_real_http.reply = reply_with_one_result_per_point
    points = grid_points(30)
    first = weather.get_series(points)
    assert len(no_real_http.calls) == 1

    second = weather.get_series(points)

    assert len(no_real_http.calls) == 1  # still 1: everything came from the cache
    assert second == first


def test_only_points_missing_from_the_cache_are_fetched(no_real_http):
    no_real_http.reply = reply_with_one_result_per_point
    weather.get_series(grid_points(10))

    weather.get_series(grid_points(15))

    assert no_real_http.points_per_call() == [10, 5]


def test_cache_key_format():
    assert weather._cache_key((32.75, -96.5), "2026-11-29") == "om:32.75:-96.50:2026-11-29"


def test_duplicate_points_are_fetched_once(no_real_http):
    no_real_http.reply = reply_with_one_result_per_point
    a = (32.75, -96.75)
    b = (33.0, -97.0)

    result = weather.get_series([a, b, a, a])

    assert no_real_http.points_per_call() == [2]
    assert list(result.keys()) == [a, b]


def test_empty_point_list_makes_no_call(no_real_http):
    assert weather.get_series([]) == {}
    assert no_real_http.calls == []


# -----------------------------------------------------------------------------
# HTTP errors
# -----------------------------------------------------------------------------


def test_429_twice_raises_rate_limited_in_server_mode(settings, no_real_http, fake_time):
    settings.WEATHER_SOURCE = "server"
    no_real_http.reply = lambda params: FakeResponse(429)
    with pytest.raises(RateLimited) as error:
        weather.get_series([(32.75, -96.75)])
    assert error.value.retry_after_s == 60
    assert len(no_real_http.calls) == 2  # first try + one retry
    assert fake_time.sleeps == [2]


def test_429_then_200_succeeds_in_server_mode(settings, no_real_http, fake_time):
    settings.WEATHER_SOURCE = "server"
    replies = [FakeResponse(429), FakeResponse(200, open_meteo_result())]
    no_real_http.reply = lambda params: replies.pop(0)

    result = weather.get_series([(32.75, -96.75)])

    assert (32.75, -96.75) in result
    assert len(no_real_http.calls) == 2
    assert fake_time.sleeps == [2]


DAILY_REASON = "Daily API request limit exceeded. Please try again tomorrow."
MINUTE_REASON = "Minutely API request limit exceeded. Please try again in one minute."


class RecordingCache:
    """A tiny dict cache that remembers the timeout of every set() (replaces weather.cache)."""

    def __init__(self):
        self.values = {}
        self.timeouts = {}

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value, timeout=None):
        self.values[key] = value
        self.timeouts[key] = timeout

    def get_many(self, keys):
        return {key: self.values[key] for key in keys if key in self.values}

    def set_many(self, mapping, timeout=None):
        for key, value in mapping.items():
            self.set(key, value, timeout)


@pytest.fixture
def no_sleep_time(fake_time):
    """The fake clock, but sleeping makes the test fail."""

    def fail_sleep(seconds):
        raise AssertionError("weather.py must not sleep in auto / browser mode")

    fake_time.sleep = fail_sleep
    return fake_time


@pytest.mark.parametrize("mode", ["auto", "browser"])
def test_daily_429_blocks_until_midnight_without_retry(monkeypatch, settings, no_real_http, no_sleep_time, mode):
    settings.WEATHER_SOURCE = mode
    recording = RecordingCache()
    monkeypatch.setattr(weather, "cache", recording)
    no_real_http.reply = lambda params: FakeResponse(429, {"reason": DAILY_REASON, "error": True})

    with pytest.raises(RateLimited):
        weather.get_series([(32.75, -96.75)])

    assert len(no_real_http.calls) == 1  # no retry
    now = int(no_sleep_time.now)
    seconds_to_midnight = 86400 - now % 86400
    assert recording.timeouts[weather.BLOCKED_CACHE_KEY] == seconds_to_midnight + 60
    assert weather.server_blocked() is True


def test_minute_429_blocks_for_60_seconds(monkeypatch, settings, no_real_http, no_sleep_time):
    settings.WEATHER_SOURCE = "auto"
    recording = RecordingCache()
    monkeypatch.setattr(weather, "cache", recording)
    no_real_http.reply = lambda params: FakeResponse(429, {"reason": MINUTE_REASON, "error": True})

    with pytest.raises(RateLimited):
        weather.get_series([(32.75, -96.75)])
    assert recording.timeouts[weather.BLOCKED_CACHE_KEY] == 60


@pytest.mark.parametrize("payload", [None, "not an object", {"error": True}, {"reason": 42}])
def test_429_without_a_readable_reason_blocks_for_60_seconds(monkeypatch, settings, no_real_http, no_sleep_time, payload):
    settings.WEATHER_SOURCE = "auto"
    recording = RecordingCache()
    monkeypatch.setattr(weather, "cache", recording)
    no_real_http.reply = lambda params: FakeResponse(429, payload)

    with pytest.raises(RateLimited):
        weather.get_series([(32.75, -96.75)])
    assert recording.timeouts[weather.BLOCKED_CACHE_KEY] == 60


def test_429_with_bad_json_blocks_for_60_seconds(settings, no_real_http, no_sleep_time):
    settings.WEATHER_SOURCE = "auto"
    no_real_http.reply = lambda params: FakeResponse(429, bad_json=True)
    with pytest.raises(RateLimited):
        weather.get_series([(32.75, -96.75)])
    assert weather.server_blocked() is True


def test_server_mode_429_also_remembers_the_block_and_retries_once(settings, no_real_http, fake_time):
    settings.WEATHER_SOURCE = "server"
    no_real_http.reply = lambda params: FakeResponse(429, {"reason": DAILY_REASON, "error": True})
    with pytest.raises(RateLimited):
        weather.get_series([(32.75, -96.75)])
    assert len(no_real_http.calls) == 2
    assert fake_time.sleeps == [2]
    assert weather.server_blocked() is True


def test_block_seconds():
    midnight = 1_795_910_400  # 2026-11-29 00:00 UTC
    assert weather.block_seconds(DAILY_REASON, midnight + 3600) == 23 * 3600 + 60
    assert weather.block_seconds(DAILY_REASON, midnight) == 86400 + 60
    assert weather.block_seconds(MINUTE_REASON, midnight) == 60
    assert weather.block_seconds("", midnight) == 60


def test_429_logs_one_warning_with_the_reason_and_no_url(settings, no_real_http, no_sleep_time, caplog):
    settings.WEATHER_SOURCE = "auto"
    no_real_http.reply = lambda params: FakeResponse(429, {"reason": DAILY_REASON, "error": True})
    with caplog.at_level("WARNING", logger="planner.services.weather"):
        with pytest.raises(RateLimited):
            weather.get_series([(32.75, -96.75)])
    warnings = [record for record in caplog.records if record.levelname == "WARNING"]
    assert len(warnings) == 1
    assert DAILY_REASON in warnings[0].getMessage()
    assert "open-meteo.com" not in caplog.text
    assert "latitude" not in caplog.text


def test_server_blocked_is_false_without_a_429():
    assert weather.server_blocked() is False


@pytest.mark.parametrize("mode", ["auto", "browser"])
def test_blocked_server_makes_no_http_call_in_auto_and_browser_mode(settings, no_real_http, mode):
    settings.WEATHER_SOURCE = mode
    cache.set(weather.BLOCKED_CACHE_KEY, DAILY_REASON, timeout=600)
    with pytest.raises(RateLimited):
        weather.get_series([(32.75, -96.75)])
    assert no_real_http.calls == []


def test_blocked_server_still_serves_cached_points(settings, no_real_http):
    settings.WEATHER_SOURCE = "auto"
    no_real_http.reply = reply_with_one_result_per_point
    weather.get_series([(32.75, -96.75)])
    cache.set(weather.BLOCKED_CACHE_KEY, DAILY_REASON, timeout=600)

    result = weather.get_series([(32.75, -96.75)])

    assert (32.75, -96.75) in result
    assert len(no_real_http.calls) == 1


def test_blocked_server_still_calls_open_meteo_in_server_mode(settings, no_real_http):
    settings.WEATHER_SOURCE = "server"
    cache.set(weather.BLOCKED_CACHE_KEY, DAILY_REASON, timeout=600)
    no_real_http.reply = reply_with_one_result_per_point
    assert (32.75, -96.75) in weather.get_series([(32.75, -96.75)])
    assert len(no_real_http.calls) == 1


def test_connection_error_raises_upstream_error_without_url(no_real_http, caplog):
    no_real_http.reply = requests.ConnectionError(
        "Max retries exceeded with url: /v1/forecast?latitude=1&key=SECRET123"
    )
    with pytest.raises(UpstreamError) as error:
        weather.get_series([(32.75, -96.75)])
    assert "SECRET123" not in error.value.message
    assert "http" not in error.value.message.lower()
    assert "/v1/forecast" not in error.value.message
    assert "SECRET123" not in caplog.text


def test_timeout_raises_upstream_error(no_real_http):
    no_real_http.reply = requests.Timeout("read timed out")
    with pytest.raises(UpstreamError):
        weather.get_series([(32.75, -96.75)])


@pytest.mark.parametrize("status", [500, 502, 503, 400])
def test_error_status_raises_upstream_error(no_real_http, status):
    no_real_http.reply = lambda params: FakeResponse(status)
    with pytest.raises(UpstreamError) as error:
        weather.get_series([(32.75, -96.75)])
    assert str(status) in error.value.message
    assert "api.open-meteo.com" not in error.value.message


def test_bad_json_raises_upstream_error(no_real_http):
    no_real_http.reply = lambda params: FakeResponse(200, bad_json=True)
    with pytest.raises(UpstreamError):
        weather.get_series([(32.75, -96.75)])


def test_failed_fetch_is_not_cached(no_real_http):
    no_real_http.reply = lambda params: FakeResponse(500)
    with pytest.raises(UpstreamError):
        weather.get_series([(32.75, -96.75)])

    no_real_http.reply = reply_with_one_result_per_point
    weather.get_series([(32.75, -96.75)])
    assert len(no_real_http.calls) == 2


# -----------------------------------------------------------------------------
# Budget (README section 7)
# -----------------------------------------------------------------------------


def test_budget_350_then_100_is_rate_limited(fake_time):
    # fake_time keeps both calls in the same minute, so the test is never flaky.
    weather.reserve_budget(350)
    with pytest.raises(RateLimited) as error:
        weather.reserve_budget(100)
    assert 1 <= error.value.retry_after_s <= 60
    assert error.value.retry_after_s == 30  # 29.5 s until the minute resets, rounded up


def test_refused_request_is_not_counted(fake_time):
    weather.reserve_budget(350)
    with pytest.raises(RateLimited):
        weather.reserve_budget(100)
    weather.reserve_budget(50)  # 350 + 50 = 400 is exactly the limit: allowed
    with pytest.raises(RateLimited):
        weather.reserve_budget(1)


def test_more_than_the_minute_limit_at_once_is_rate_limited(fake_time):
    with pytest.raises(RateLimited):
        weather.reserve_budget(401)


def test_budget_resets_in_the_next_minute(fake_time):
    weather.reserve_budget(400)
    fake_time.now += 60
    weather.reserve_budget(400)  # no error


def test_hour_limit(fake_time):
    for _ in range(10):  # 10 minutes x 400 = 4,000, the hour limit
        weather.reserve_budget(400)
        fake_time.now += 60
    with pytest.raises(RateLimited) as error:
        weather.reserve_budget(1)
    # fake_time is now 10 min 30.5 s into the hour, so the hour resets in 49 min 29.5 s.
    assert error.value.retry_after_s == 3600 - 630


def test_day_limit(fake_time):
    for _ in range(2):  # 2 hours x 4,000 = 8,000, the day limit
        for _ in range(10):
            weather.reserve_budget(400)
            fake_time.now += 60
        fake_time.now += 3600
    with pytest.raises(RateLimited) as error:
        weather.reserve_budget(1)
    seconds_into_day = fake_time.now % 86400
    assert error.value.retry_after_s == pytest.approx(86400 - seconds_into_day, abs=1)


def test_zero_points_reserve_nothing(fake_time):
    weather.reserve_budget(0)
    weather.reserve_budget(400)  # still the full minute budget


def test_budget_is_checked_before_any_http_call(no_real_http):
    no_real_http.reply = reply_with_one_result_per_point
    weather.reserve_budget(400)
    with pytest.raises(RateLimited):
        weather.get_series([(32.75, -96.75)])
    assert no_real_http.calls == []


def test_budget_counters_survive_an_idle_hour_with_the_file_cache(monkeypatch, tmp_path):
    """Production uses FileBasedCache with a default TIMEOUT of 3600 s.

    The day counter must still be there after 2 idle hours (same day).
    FileBasedCache.incr() would write it back with the 1-hour default timeout.
    """
    file_cache = FileBasedCache(str(tmp_path), {"TIMEOUT": 3600})
    monkeypatch.setattr(weather, "cache", file_cache)
    day_start = 1_800_000_000 - 1_800_000_000 % 86400
    clock = {"now": day_start + 1000.0}
    # Patch the real time module: the file cache reads time.time() for its expiry too.
    monkeypatch.setattr(time, "time", lambda: clock["now"])

    weather.reserve_budget(10)
    weather.reserve_budget(5)
    clock["now"] += 2 * 3600

    day_key = f"wxbudget:day:{int(clock['now'] // 86400)}"
    assert file_cache.get(day_key) == 15


def test_budget_minute_counter_expires_when_its_window_ends(monkeypatch, tmp_path):
    file_cache = FileBasedCache(str(tmp_path), {"TIMEOUT": 3600})
    monkeypatch.setattr(weather, "cache", file_cache)
    clock = {"now": 1_800_000_030.5}  # 29.5 s before the minute ends
    monkeypatch.setattr(time, "time", lambda: clock["now"])

    weather.reserve_budget(10)
    minute_key = f"wxbudget:minute:{int(clock['now'] // 60)}"
    assert file_cache.get(minute_key) == 10
    clock["now"] += 31  # the window has ended
    assert file_cache.get(minute_key) is None


def test_cached_points_use_no_budget(no_real_http):
    no_real_http.reply = reply_with_one_result_per_point
    points = grid_points(300)
    weather.get_series(points)  # uses 300 of 400

    weather.get_series(points)  # all cached: no budget needed
    weather.reserve_budget(100)  # 300 + 100 = 400: still allowed


# -----------------------------------------------------------------------------
# FAKE_WEATHER
# -----------------------------------------------------------------------------


@override_settings(FAKE_WEATHER=True)
def test_fake_weather_makes_no_http_calls_and_uses_no_budget(no_real_http):
    points = [(32.75, -96.75), (39.75, -105.0), (32.75, -96.75)]

    result = weather.get_series(points)

    assert no_real_http.calls == []
    assert list(result.keys()) == [(32.75, -96.75), (39.75, -105.0)]
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday_start = int(today.timestamp()) - 86400
    for series in result.values():
        assert len(series["times"]) == 264  # 1 past day + 10 forecast days
        assert series["times"][0] == yesterday_start
    weather.reserve_budget(400)  # the budget is still empty


@override_settings(FAKE_WEATHER=True)
def test_series_covers_a_plan_that_started_just_before_midnight(no_real_http):
    """A plan whose "now" is 23:59:57 UTC can fetch its weather after 00:00 UTC.

    Its first ETA needs the 23:00 hour of the previous day, so it must be in the series.
    """
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    series = weather.get_series([(32.75, -96.75)])[(32.75, -96.75)]
    just_before_midnight = int(today.timestamp()) - 3
    assert pick_values(series, just_before_midnight) is not None
