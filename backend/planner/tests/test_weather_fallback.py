"""Tests for the browser weather fallback (WEATHER_SOURCE, 409 WEATHER_NEEDED, "weather").

No network: TomTom and Open-Meteo are monkeypatched. The browser's job is done
in the tests with fake_weather values, like the real browser would do with the
Open-Meteo answer.
"""

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from django.core.cache import cache
from django.test import Client

from planner.errors import RateLimited, UpstreamError
from planner.services import fake_weather, heatmap, plan, weather
from planner.services.geo import snap, unique_points
from planner.tests.test_api import (
    RouteCalls,
    assert_error,
    fake_get_series,
    fixture_routes,
    plan_body,
    post_plan,
)

HOUR = 3600
VARIABLES = ("wind", "gust", "rain", "showers", "snow")
TRY_PLAN_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "try_plan.py"


# ---------------------------------------------------------------------------
# Helpers and fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def routes_fake(monkeypatch):
    fake = RouteCalls()
    monkeypatch.setattr("planner.services.tomtom.calculate_routes", fake)
    return fake


class SeriesCalls:
    """A fake weather.get_series that records its calls and can raise an error."""

    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def __call__(self, points):
        self.calls.append(list(points))
        if self.error is not None:
            raise self.error
        return fake_get_series(points)


@pytest.fixture
def server_weather(monkeypatch):
    fake = SeriesCalls()
    monkeypatch.setattr(weather, "get_series", fake)
    return fake


def browser_payload(weather_request, skip_points=()):
    """Do the browser's job with fake_weather: one row per point and variable.

    The values are not rounded, like the browser sends them (rain has 3 decimals).

    Points in skip_points are left out (the browser did not send them).
    """
    start_unix = weather_request["start_unix"]
    hours = weather_request["hours"]
    payload = {"start_unix": start_unix, "hours": hours, "points": []}
    for name in VARIABLES:
        payload[name] = []
    for lat, lon in weather_request["points"]:
        if (lat, lon) in skip_points:
            continue
        payload["points"].append([lat, lon])
        rows = {name: [] for name in VARIABLES}
        for i in range(hours):
            values = fake_weather.values_at(lat, lon, start_unix // HOUR + i)
            for name, value in zip(VARIABLES, values):
                rows[name].append(value)
        for name in VARIABLES:
            payload[name].append(rows[name])
    return payload


def ask_for_weather(client, body):
    """POST a plan that must answer 409 WEATHER_NEEDED; return its weather_request."""
    response = post_plan(client, body)
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "WEATHER_NEEDED"
    return error["weather_request"]


def small_weather(**changes):
    """A small valid "weather" field (validation runs before any routing)."""
    start = int(datetime.now(timezone.utc).timestamp()) // HOUR * HOUR
    payload = {"start_unix": start, "hours": 3, "points": [[32.75, -96.75]]}
    for name in VARIABLES:
        payload[name] = [[1.0, 2.0, None]]
    payload.update(changes)
    return payload


def unix(text):
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


# ---------------------------------------------------------------------------
# WEATHER_SOURCE=browser: 409, then 200 with the browser's weather
# ---------------------------------------------------------------------------


def test_browser_mode_answers_409_with_the_weather_request(settings, routes_fake, server_weather):
    settings.WEATHER_SOURCE = "browser"
    response = post_plan(Client(), plan_body())

    error = assert_error(response, 409, "WEATHER_NEEDED")
    assert set(error) == {"code", "message", "weather_request"}
    assert error["message"] == (
        "The server's shared weather quota is used up. Your browser will download the forecast."
    )
    request = error["weather_request"]
    assert set(request) == {"points", "start_unix", "hours", "open_meteo"}
    assert request["open_meteo"] == {
        "url": "https://api.open-meteo.com/v1/forecast",
        "params": weather.QUERY_PARAMS,
        "chunk_size": 100,
    }
    points = [tuple(point) for point in request["points"]]
    assert len(points) == len(set(points))  # unique
    assert request["start_unix"] % HOUR == 0
    assert 1 <= request["hours"] <= 264
    assert server_weather.calls == []  # the server never asked Open-Meteo


def test_points_are_lattice_first_then_cells_and_hours_cover_everything(settings, routes_fake, server_weather):
    settings.WEATHER_SOURCE = "browser"
    client = Client()
    body = plan_body()
    request = ask_for_weather(client, body)
    response = post_plan(client, {**body, "weather": browser_payload(request)})
    assert response.status_code == 200
    result = response.json()

    # The checkpoint weather points (0.25-degree grid, first-seen order) come first.
    lattice = []
    for route in result["routes"]:
        for cp in route["checkpoints"]:
            lattice.append(snap(cp["lat"], cp["lon"], 0.25))
    lattice = unique_points(lattice)
    points = [tuple(point) for point in request["points"]]
    assert points[: len(lattice)] == lattice
    # Then the heatmap cell centers that are not already in the list.
    cells = [(lat, lon) for lon, lat in result["heatmap"]["cells"]]
    assert set(points[len(lattice):]) == set(cells) - set(lattice)
    assert set(cells) <= set(points)

    # The hours cover every checkpoint ETA (floor and ceil hour) and the 49 heatmap hours.
    first = request["start_unix"]
    end = first + request["hours"] * HOUR  # exclusive
    for route in result["routes"]:
        for cp in route["checkpoints"]:
            eta = unix(cp["eta_iso"])
            assert first <= heatmap.floor_to_hour(eta)
            assert heatmap.floor_to_hour(eta) + HOUR < end
    heatmap_start = unix(result["heatmap"]["start_iso"])
    assert first <= heatmap_start
    assert heatmap_start + 48 * HOUR < end


def test_second_post_with_the_browser_weather_is_a_full_plan(settings, routes_fake, server_weather):
    settings.WEATHER_SOURCE = "browser"
    client = Client()
    body = plan_body()
    request = ask_for_weather(client, body)

    response = post_plan(client, {**body, "weather": browser_payload(request)})

    assert response.status_code == 200
    result = response.json()
    assert result["weather_source"] == "browser"
    assert result["synthetic_weather"] is False
    for route in result["routes"]:
        for cp in route["checkpoints"]:
            assert cp["no_data"] is False
            assert cp["risk"] is not None
    grid = result["heatmap"]
    assert grid is not None
    assert all(value != heatmap.NO_DATA for row in grid["risk"] for value in row)
    assert server_weather.calls == []  # browser data only, never the server


def test_points_the_browser_did_not_send_are_no_data(settings, routes_fake, server_weather):
    settings.WEATHER_SOURCE = "browser"
    client = Client()
    body = plan_body()
    request = ask_for_weather(client, body)
    first_point = tuple(request["points"][0])

    response = post_plan(client, {**body, "weather": browser_payload(request, skip_points={first_point})})

    assert response.status_code == 200
    missing = 0
    for route in response.json()["routes"]:
        for cp in route["checkpoints"]:
            if snap(cp["lat"], cp["lon"], 0.25) == first_point:
                assert cp["no_data"] is True
                assert cp["risk"] is None
                assert cp["risk_label"] == "No data"
                missing += 1
            else:
                assert cp["no_data"] is False
    assert missing >= 1


def test_browser_weather_is_not_cached_on_the_server(settings, routes_fake, server_weather):
    settings.WEATHER_SOURCE = "browser"
    client = Client()
    body = plan_body()
    request = ask_for_weather(client, body)
    post_plan(client, {**body, "weather": browser_payload(request)})

    # The next plan without "weather" asks the browser again.
    ask_for_weather(client, body)
    lat, lon = request["points"][0]
    today = datetime.now(timezone.utc).date().isoformat()
    assert cache.get(f"om:{lat:.2f}:{lon:.2f}:{today}") is None


def test_trip_six_days_ahead_works_with_the_browser_weather(settings, routes_fake, server_weather):
    settings.WEATHER_SOURCE = "browser"
    client = Client()
    body = plan_body(departure_iso=(datetime.now(timezone.utc) + timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    request = ask_for_weather(client, body)
    payload = browser_payload(request)
    assert len(json.dumps(payload)) < settings.DATA_UPLOAD_MAX_MEMORY_SIZE

    response = post_plan(client, {**body, "weather": payload})

    assert response.status_code == 200
    assert response.json()["heatmap"]["window_start"] == "departure"


def test_dallas_denver_weather_payload_is_under_2_mb(settings, routes_fake, server_weather):
    settings.WEATHER_SOURCE = "browser"
    request = ask_for_weather(Client(), plan_body())  # departure in 3 h, fixture routes
    size = len(json.dumps(browser_payload(request)).encode("utf-8"))
    assert size < 2 * 1024 * 1024


# ---------------------------------------------------------------------------
# WEATHER_SOURCE=auto and server, FAKE_WEATHER
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error", [RateLimited("Weather service is busy.", retry_after_s=60), UpstreamError("Weather service down.")]
)
def test_auto_mode_falls_back_when_the_server_weather_fails(settings, monkeypatch, routes_fake, error):
    settings.WEATHER_SOURCE = "auto"
    fake = SeriesCalls(error=error)
    monkeypatch.setattr(weather, "get_series", fake)

    response = post_plan(Client(), plan_body())

    error_body = assert_error(response, 409, "WEATHER_NEEDED")
    assert len(error_body["weather_request"]["points"]) > 0
    assert len(fake.calls) == 1  # the server tried once


class FakeOpenMeteoAnswer:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


def test_auto_mode_falls_back_when_open_meteo_blocks_the_heatmap(settings, monkeypatch, routes_fake):
    """The checkpoint weather works, then Open-Meteo answers 429 (daily limit) for the heatmap cells."""
    settings.WEATHER_SOURCE = "auto"
    calls = []

    def fake_get(url, params=None, timeout=None):
        calls.append(params)
        if len(calls) >= 2:  # the checkpoints need 1 chunk; the heatmap cells come next
            reason = "Daily API request limit exceeded. Please try again tomorrow."
            return FakeOpenMeteoAnswer(429, {"reason": reason, "error": True})
        lats = [float(text) for text in params["latitude"].split(",")]
        lons = [float(text) for text in params["longitude"].split(",")]
        results = []
        for lat, lon in zip(lats, lons):
            series = fake_weather.series(lat, lon, weather._series_start_unix(), weather.SERIES_HOURS)
            hourly = {
                "time": series["times"],
                "wind_speed_10m": series["wind"],
                "wind_gusts_10m": series["gust"],
                "rain": series["rain"],
                "showers": series["showers"],
                "snowfall": series["snow"],
            }
            results.append({"hourly": hourly, "hourly_units": {"snowfall": "inch"}})
        return FakeOpenMeteoAnswer(200, results if len(results) > 1 else results[0])

    monkeypatch.setattr(weather.SESSION, "get", fake_get)

    response = post_plan(Client(), plan_body())

    assert len(calls) == 2  # the checkpoints, then one refused heatmap request
    assert weather.server_blocked()
    request = assert_error(response, 409, "WEATHER_NEEDED")["weather_request"]
    assert len(request["points"]) > 0


def test_auto_mode_skips_the_server_while_it_is_blocked(settings, routes_fake, server_weather):
    settings.WEATHER_SOURCE = "auto"
    cache.set(weather.BLOCKED_CACHE_KEY, "Daily API request limit exceeded.", timeout=600)

    assert_error(post_plan(Client(), plan_body()), 409, "WEATHER_NEEDED")
    assert server_weather.calls == []


def test_auto_mode_uses_the_server_weather_when_it_works(settings, routes_fake, server_weather):
    settings.WEATHER_SOURCE = "auto"
    response = post_plan(Client(), plan_body())
    assert response.status_code == 200
    assert response.json()["weather_source"] == "server"


def test_auto_mode_accepts_the_browser_weather(settings, routes_fake, server_weather):
    settings.WEATHER_SOURCE = "auto"
    cache.set(weather.BLOCKED_CACHE_KEY, "unknown", timeout=600)
    client = Client()
    body = plan_body()
    request = ask_for_weather(client, body)
    response = post_plan(client, {**body, "weather": browser_payload(request)})
    assert response.status_code == 200
    assert response.json()["weather_source"] == "browser"


def test_server_mode_still_answers_503_and_ignores_the_block(settings, monkeypatch, routes_fake):
    settings.WEATHER_SOURCE = "server"
    cache.set(weather.BLOCKED_CACHE_KEY, "unknown", timeout=600)
    fake = SeriesCalls(error=RateLimited("Weather service is busy. Try again in 60 s.", retry_after_s=60))
    monkeypatch.setattr(weather, "get_series", fake)

    error = assert_error(post_plan(Client(), plan_body()), 503, "RATE_LIMITED")
    assert error["retry_after_s"] == 60
    assert len(fake.calls) == 1


def test_server_mode_uses_the_server_even_when_weather_is_sent(settings, routes_fake, server_weather):
    settings.WEATHER_SOURCE = "server"
    response = post_plan(Client(), plan_body(weather=small_weather()))
    assert response.status_code == 200
    assert response.json()["weather_source"] == "server"
    assert len(server_weather.calls) >= 1


@pytest.mark.parametrize("mode", ["server", "auto", "browser"])
def test_fake_weather_always_wins(settings, monkeypatch, routes_fake, mode):
    settings.WEATHER_SOURCE = mode
    settings.FAKE_WEATHER = True
    cache.set(weather.BLOCKED_CACHE_KEY, "unknown", timeout=600)
    monkeypatch.setattr(weather, "SESSION", None)  # any HTTP call would fail

    response = post_plan(Client(), plan_body(weather=small_weather()))

    assert response.status_code == 200
    body = response.json()
    assert body["weather_source"] == "synthetic"
    assert body["synthetic_weather"] is True


# ---------------------------------------------------------------------------
# Validation of the "weather" field
# ---------------------------------------------------------------------------


def _start_now():
    return int(datetime.now(timezone.utc).timestamp()) // HOUR * HOUR


@pytest.mark.parametrize(
    "changes",
    [
        {"wind": [[1.0, 2.0]]},  # a row with 2 values instead of 3
        {"gust": [[1.0, 2.0, 3.0], [1.0, 2.0, 3.0]]},  # 2 rows for 1 point
        {"rain": "not a list"},
        {"snow": [[1.0, 900, 2.0]]},  # value above 500
        {"showers": [[1.0, -0.5, 2.0]]},  # negative value
        {"wind": [[1.0, True, 2.0]]},  # a boolean is not a number
        {"wind": [[1.0, "3", 2.0]]},  # a text is not a number
        {"start_unix": "soon"},
        {"start_unix": 1_764_432_001},  # not a whole hour
        {"start_unix": 1_000_000_800},  # far in the past (2001)
        {"hours": 0},
        {"hours": 265},
        {"points": []},
        {"points": [[95.0, -96.75]]},  # latitude out of range
        {"points": [[32.75]]},
    ],
)
def test_invalid_weather_is_400_on_the_weather_field(routes_fake, server_weather, changes):
    response = post_plan(Client(), plan_body(weather=small_weather(**changes)))
    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert error["field"] == "weather"


HUGE_INT = int("9" * 400)  # too big to become a float


@pytest.mark.parametrize(
    "changes",
    [
        {"points": [[HUGE_INT, -96.75]]},  # as a latitude
        {"points": [[32.75, -HUGE_INT]]},  # as a longitude
        {"wind": [[HUGE_INT, 1.0, 2.0]]},  # as a value
    ],
)
def test_huge_integer_in_weather_is_400_not_500(routes_fake, server_weather, changes):
    response = post_plan(Client(), plan_body(weather=small_weather(**changes)))
    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert error["field"] == "weather"


def test_body_over_the_upload_limit_is_413(settings, routes_fake, server_weather):
    filler = "x" * (settings.DATA_UPLOAD_MAX_MEMORY_SIZE + 1)
    response = Client().post(
        "/api/plan/", data=json.dumps(plan_body(padding=filler)), content_type="application/json"
    )
    error = assert_error(response, 413, "BAD_REQUEST")
    assert error["message"] == "The request is too large."
    assert server_weather.calls == []


def test_very_deeply_nested_json_is_400_not_500(routes_fake, server_weather):
    response = Client().post("/api/plan/", data="[" * 200_000, content_type="application/json")
    assert_error(response, 400, "VALIDATION_ERROR")


def test_start_unix_far_in_the_future_is_400(routes_fake, server_weather):
    too_late = _start_now() + 11 * 24 * HOUR
    error = assert_error(post_plan(Client(), plan_body(weather=small_weather(start_unix=too_late))), 400, "VALIDATION_ERROR")
    assert error["field"] == "weather"


def test_weather_that_is_not_an_object_is_400(routes_fake, server_weather):
    error = assert_error(post_plan(Client(), plan_body(weather=[1, 2])), 400, "VALIDATION_ERROR")
    assert error["field"] == "weather"


def test_too_many_points_is_400(routes_fake, server_weather):
    count = 1001
    payload = small_weather(hours=1, points=[[30.0, -100.0]] * count)
    for name in VARIABLES:
        payload[name] = [[1.0]] * count
    error = assert_error(post_plan(Client(), plan_body(weather=payload)), 400, "VALIDATION_ERROR")
    assert error["field"] == "weather"


def test_null_values_are_valid(settings, routes_fake, server_weather):
    settings.WEATHER_SOURCE = "browser"
    payload = small_weather()
    for name in VARIABLES:
        payload[name] = [[None, None, None]]
    response = post_plan(Client(), plan_body(weather=payload))
    assert response.status_code == 200  # all its checkpoints are simply "No data"


def test_upload_limit_is_6_mb(settings):
    assert settings.DATA_UPLOAD_MAX_MEMORY_SIZE == 6 * 1024 * 1024


# ---------------------------------------------------------------------------
# Pure helpers in plan.py
# ---------------------------------------------------------------------------

NOW = datetime(2026, 12, 1, 10, 20, 30, tzinfo=timezone.utc)
SERIES_START = int(datetime(2026, 11, 30, tzinfo=timezone.utc).timestamp())  # yesterday 00:00 UTC


def make_req(departure):
    return {
        "origin": {"label": "Dallas, TX", "lat": 32.7767, "lon": -96.797},
        "destination": {"label": "Denver, CO", "lat": 39.7392, "lon": -104.9903},
        "departure_utc": departure,
        "depart_now": False,
        "load_lb": 42000,
        "interval_miles": 25,
        "vehicle_weight_kg": 34051,
        "assumed_tare_kg": 15000,
        "synthetic_weather": False,
    }


def plan_routes():
    return [{**route, "source": "tomtom", "via": None} for route in fixture_routes()[:2]]


def test_window_for_a_departure_in_3_hours_starts_an_hour_before_now():
    request = plan.weather_request_for(make_req(NOW + timedelta(hours=3)), plan_routes(), NOW)
    now_hour = heatmap.floor_to_hour(NOW.timestamp())
    assert request["start_unix"] == now_hour - HOUR
    # The heatmap ends at now_hour + 48 h; the trip ends earlier, so the end is that + 2 h margin.
    assert request["start_unix"] + request["hours"] * HOUR == now_hour + 48 * HOUR + 2 * HOUR
    assert request["hours"] == 51


def test_window_is_clamped_to_the_open_meteo_hours():
    # The API allows 7 days ahead; 9 days makes the window pass the series end (Dec 11 00:00).
    departure = NOW + timedelta(days=9)
    request = plan.weather_request_for(make_req(departure), plan_routes(), NOW)
    series_end = SERIES_START + weather.SERIES_HOURS * HOUR
    assert request["start_unix"] == heatmap.floor_to_hour(departure.timestamp()) - HOUR
    assert request["start_unix"] + request["hours"] * HOUR == series_end
    assert request["hours"] == 15  # Dec 10 09:00 up to Dec 11 00:00


def test_window_for_a_departure_7_days_ahead_starts_at_the_departure():
    departure = NOW + timedelta(days=7)
    request = plan.weather_request_for(make_req(departure), plan_routes(), NOW)
    assert request["start_unix"] == heatmap.floor_to_hour(departure.timestamp()) - HOUR
    assert request["hours"] == 51  # heatmap 49 hours from the departure hour + margins


def test_window_starts_at_the_first_eta_when_it_is_before_the_heatmap():
    # A departure up to 1 hour in the past: the first checkpoint ETA is before "now".
    departure = NOW - timedelta(minutes=50)  # 09:30:30
    request = plan.weather_request_for(make_req(departure), plan_routes(), NOW)
    assert request["start_unix"] == int(datetime(2026, 12, 1, 8, tzinfo=timezone.utc).timestamp())


def open_meteo_series_for(now):
    """The server's series_for with fake weather: 264 hours from yesterday 00:00 UTC, like Open-Meteo."""
    start = int(now.timestamp()) // 86400 * 86400 - 86400

    def series_for(points):
        return {point: fake_weather.series(point[0], point[1], start, weather.SERIES_HOURS) for point in points}

    return series_for


def without_weather_source(result):
    result = dict(result)
    result.pop("weather_source")
    return result


@pytest.mark.parametrize(
    "departure, depart_now, interval",
    [
        (NOW + timedelta(hours=3), False, 25),
        (NOW.replace(microsecond=0), True, 25),
        (NOW - timedelta(minutes=50), False, 25),
        (NOW + timedelta(days=6), False, 25),
        (NOW + timedelta(hours=49), False, 10),
        (NOW + timedelta(hours=47, minutes=30), False, 50),
    ],
)
def test_browser_weather_gives_the_same_plan_as_the_server(departure, depart_now, interval):
    # The same forecast, once from the server and once sent by the browser,
    # must give exactly the same plan (checkpoints, stats, ranking, heatmap).
    req = {**make_req(departure), "depart_now": depart_now, "interval_miles": interval}
    routes = plan_routes()
    request = plan.weather_request_for(req, routes, NOW)

    server_plan = plan.assemble_plan(req, routes, open_meteo_series_for(NOW), NOW)
    browser_plan = plan.assemble_plan(req, routes, plan.browser_series_for(browser_payload(request)), NOW)

    assert without_weather_source(browser_plan) == without_weather_source(server_plan)


@pytest.mark.parametrize("departure_after_now_hour", [timedelta(hours=49), timedelta(hours=49, minutes=30)])
def test_second_request_in_the_next_hour_still_has_the_whole_heatmap(departure_after_now_hour):
    # The 409 answer is made at 10:59:57, the second request arrives 8 s later (11:00:05).
    # A departure 49-50 h ahead: the first heatmap starts at the departure, the second one "now".
    first_now = datetime(2026, 12, 1, 10, 59, 57, tzinfo=timezone.utc)
    second_now = first_now + timedelta(seconds=8)
    departure = datetime(2026, 12, 1, 10, tzinfo=timezone.utc) + departure_after_now_hour
    req = make_req(departure)
    routes = plan_routes()
    request = plan.weather_request_for(req, routes, first_now)

    server_plan = plan.assemble_plan(req, routes, open_meteo_series_for(second_now), second_now)
    browser_plan = plan.assemble_plan(req, routes, plan.browser_series_for(browser_payload(request)), second_now)

    assert browser_plan["heatmap"]["window_start"] == "now"
    assert without_weather_source(browser_plan) == without_weather_source(server_plan)
    assert request["hours"] <= weather.SERIES_HOURS


def test_dry_run_does_not_call_any_weather(monkeypatch):
    # weather_request_for must never reach weather.get_series (no Open-Meteo call).
    monkeypatch.setattr(weather, "get_series", SeriesCalls(error=AssertionError("weather was fetched")))
    request = plan.weather_request_for(make_req(NOW + timedelta(hours=3)), plan_routes(), NOW)
    assert len(request["points"]) > 0


def test_browser_series_for_returns_series_in_the_normal_shape():
    payload = {
        "start_unix": 7200,
        "hours": 2,
        "points": [(32.75, -96.75), (33.0, -97.0)],
        "wind": [[10.0, 11.0], [5.0, None]],
        "gust": [[15.0, 16.0], [6.0, 7.0]],
        "rain": [[0.0, 0.1], [0.0, 0.0]],
        "showers": [[0.0, 0.0], [0.0, 0.0]],
        "snow": [[0.0, 0.0], [0.2, 0.3]],
    }
    series_for = plan.browser_series_for(payload)

    # 32.750000000000004 (float noise) still finds the point; (40.0, -100.0) was not sent.
    result = series_for([(32.750000000000004, -96.75), (33.0, -97.0), (40.0, -100.0)])

    assert set(result) == {(32.750000000000004, -96.75), (33.0, -97.0)}
    assert result[(33.0, -97.0)] == {
        "times": [7200, 10800],
        "wind": [5.0, None],
        "gust": [6.0, 7.0],
        "rain": [0.0, 0.0],
        "showers": [0.0, 0.0],
        "snow": [0.2, 0.3],
    }


def test_assemble_plan_reads_weather_source_from_req():
    req = {**make_req(NOW + timedelta(hours=3)), "weather_source": "browser"}
    result = plan.assemble_plan(req, plan_routes(), lambda points: {}, NOW)
    assert result["weather_source"] == "browser"
    without = plan.assemble_plan(make_req(NOW + timedelta(hours=3)), plan_routes(), lambda points: {}, NOW)
    assert without["weather_source"] == "server"


# ---------------------------------------------------------------------------
# scripts/try_plan.py: the browser's job in Python (pure parts)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def try_plan():
    spec = importlib.util.spec_from_file_location("try_plan", TRY_PLAN_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def open_meteo_result(times, snow_unit="inch", **hourly):
    result = {"hourly_units": {"snowfall": snow_unit}, "hourly": {"time": times}}
    result["hourly"].update(hourly)
    return result


def test_slice_hours_matches_by_time_and_does_not_round(try_plan):
    times = [3600, 7200, 10800]
    values = [1.234, 0.016, None]
    # Hours 7200, 10800, 14400: the last one is not in the answer.
    assert try_plan.slice_hours(times, values, 7200, 3) == [0.016, None, None]
    assert try_plan.slice_hours(times, values, 0, 2) == [None, 1.234]


@pytest.mark.parametrize(
    "value, expected",
    [
        (0.016, 0.016),
        (12, 12),
        (None, None),
        ("3", None),  # not a number
        (True, None),  # a boolean is not a number
        (float("nan"), None),
        (float("inf"), None),
        (-0.1, None),  # outside 0..500
        (500.5, None),
    ],
)
def test_clean_value_follows_the_browser_rules(try_plan, value, expected):
    assert try_plan.clean_value(value) == expected


def test_clean_value_checks_the_range_after_the_cm_to_inch_change(try_plan):
    assert try_plan.clean_value(1000, 2.54) == pytest.approx(393.7, abs=0.01)  # 1000 cm is fine in inches


def test_download_weather_blames_open_meteo_when_it_cannot_be_reached(try_plan, monkeypatch):
    def fail(*args, **kwargs):
        raise try_plan.requests.ConnectTimeout("no answer")

    monkeypatch.setattr(try_plan.requests, "get", fail)
    request = {
        "points": [[32.75, -96.75]],
        "start_unix": 3600,
        "hours": 1,
        "open_meteo": {"url": "https://api.open-meteo.com/v1/forecast", "params": {}, "chunk_size": 100},
    }
    with pytest.raises(try_plan.WeatherDownloadError, match="Could not reach Open-Meteo: ConnectTimeout"):
        try_plan.download_weather(request)


def test_point_weather_converts_cm_snow_to_inches(try_plan):
    result = open_meteo_result(
        [3600, 7200],
        snow_unit="cm",
        wind_speed_10m=[10.0, 12.0],
        wind_gusts_10m=[15.0, 18.0],
        rain=[0.0, 0.05],
        showers=[0.0, 0.01],
        snowfall=[2.54, None],
    )
    values = try_plan.point_weather(result, 3600, 2)
    assert values == {
        "wind": [10.0, 12.0],
        "gust": [15.0, 18.0],
        "rain": [0.0, 0.05],
        "showers": [0.0, 0.01],
        "snow": [1.0, None],
    }


def test_point_weather_keeps_inch_snow_and_fills_missing_variables(try_plan):
    result = open_meteo_result([3600], wind_speed_10m=[10.0], snowfall=[0.5])
    values = try_plan.point_weather(result, 3600, 1)
    assert values["snow"] == [0.5]
    assert values["gust"] == [None]  # Open-Meteo sent no gusts


def test_try_plan_payload_is_accepted_by_the_api(settings, routes_fake, server_weather, try_plan):
    settings.WEATHER_SOURCE = "browser"
    client = Client()
    body = plan_body()
    request = ask_for_weather(client, body)

    # Fake Open-Meteo answers: the full 264-hour series of every point, snow in cm.
    now = int(datetime.now(timezone.utc).timestamp())
    series_start = now - now % 86400 - 86400
    results = []
    for lat, lon in request["points"]:
        series = fake_weather.series(lat, lon, series_start, weather.SERIES_HOURS)
        results.append(
            open_meteo_result(
                series["times"],
                snow_unit="cm",
                wind_speed_10m=series["wind"],
                wind_gusts_10m=series["gust"],
                rain=series["rain"],
                showers=series["showers"],
                snowfall=[value * 2.54 for value in series["snow"]],
            )
        )
    payload = try_plan.weather_payload(request, results)
    assert len(payload["wind"]) == len(request["points"])
    assert all(len(row) == request["hours"] for row in payload["snow"])

    response = post_plan(client, {**body, "weather": payload})
    assert response.status_code == 200
    assert response.json()["weather_source"] == "browser"


def test_weather_request_of_reads_only_weather_needed(try_plan):
    class Answer:
        def __init__(self, status_code, body):
            self.status_code = status_code
            self._body = body

        def json(self):
            return self._body

    request = {"points": [[1.0, 2.0]]}
    assert try_plan.weather_request_of(
        Answer(409, {"error": {"code": "WEATHER_NEEDED", "weather_request": request}})
    ) == request
    assert try_plan.weather_request_of(Answer(503, {"error": {"code": "RATE_LIMITED"}})) is None
    assert try_plan.weather_request_of(Answer(409, {"error": {"code": "OTHER"}})) is None
