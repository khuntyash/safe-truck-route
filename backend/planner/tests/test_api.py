"""API tests: health, geocode and plan endpoints. No network: TomTom and weather are monkeypatched."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from django.test import Client

from planner.errors import NoRoute, RateLimited, UpstreamError
from planner.services import fake_weather, plan, tomtom, weather

FIXTURES = Path(__file__).parent / "fixtures"

PLAN_URL = "/api/plan/"
GEOCODE_URL = "/api/geocode/"


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def fixture_routes():
    """Real TomTom answers: the 2 Dallas-Denver routes, then the midpoint detour route."""
    routes = []
    for name in ("tomtom_dallas_denver.json", "tomtom_dallas_denver_detour.json"):
        data = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
        routes.extend(tomtom.parse_response(data))
    return routes


def fake_get_series(points):
    day_start = int(now_utc().timestamp()) // 86400 * 86400
    return {point: fake_weather.series(point[0], point[1], day_start, 240) for point in points}


def plan_body(**changes):
    body = {
        "origin": {"label": "Dallas, TX", "lat": 32.7767, "lon": -96.797},
        "destination": {"label": "Denver, CO", "lat": 39.7392, "lon": -104.9903},
        "departure_iso": iso(now_utc() + timedelta(hours=3)),
        "load_lb": 38000,
        "interval_miles": 25,
    }
    body.update(changes)
    return body


def post_plan(client, body):
    return client.post(PLAN_URL, data=json.dumps(body), content_type="application/json")


class RouteCalls:
    """Fake tomtom.calculate_routes that records its arguments."""

    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def __call__(self, origin, dest, departure_utc, depart_now, vehicle_weight_kg, via=None, max_alternatives=2):
        self.calls.append(
            {"origin": origin, "dest": dest, "departure_utc": departure_utc, "depart_now": depart_now,
             "vehicle_weight_kg": vehicle_weight_kg}
        )
        if self.error is not None:
            raise self.error
        return fixture_routes()


@pytest.fixture
def routes_fake(monkeypatch):
    fake = RouteCalls()
    monkeypatch.setattr(tomtom, "calculate_routes", fake)
    return fake


@pytest.fixture
def weather_fake(monkeypatch):
    monkeypatch.setattr(weather, "get_series", fake_get_series)


def assert_error(response, status, code):
    assert response.status_code == status
    body = response.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    return body["error"]


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


def test_health_returns_ok():
    response = Client().get("/api/health/")
    assert response.status_code == 200
    assert response.json() == {"ok": True}


@pytest.mark.parametrize("method, path", [("get", "/api/does-not-exist/"), ("post", "/api/nope")])
def test_unknown_api_path_is_json_404(method, path):
    response = getattr(Client(), method)(path)
    assert response["Content-Type"].startswith("application/json")
    assert_error(response, 404, "NOT_FOUND")


@pytest.mark.parametrize("debug", [False, True])
def test_post_plan_without_trailing_slash_is_json_not_a_redirect_or_html(settings, debug):
    # With DEBUG=True, Django's APPEND_SLASH would raise a RuntimeError (HTML debug page).
    settings.DEBUG = debug
    response = Client().post("/api/plan", data=json.dumps(plan_body()), content_type="application/json")
    assert response["Content-Type"].startswith("application/json")
    assert_error(response, 404, "NOT_FOUND")


def test_health_is_never_throttled():
    client = Client()
    for _ in range(70):
        assert client.get("/api/health/").status_code == 200


# ---------------------------------------------------------------------------
# Geocode
# ---------------------------------------------------------------------------


def test_geocode_returns_results(monkeypatch):
    queries = []

    def fake_geocode(query):
        queries.append(query)
        return [{"label": "Dallas, TX", "lat": 32.7767, "lon": -96.797}]

    monkeypatch.setattr(tomtom, "geocode", fake_geocode)
    response = Client().get(GEOCODE_URL, {"q": "  Dallas  "})
    assert response.status_code == 200
    assert response.json() == {"results": [{"label": "Dallas, TX", "lat": 32.7767, "lon": -96.797}]}
    assert queries == ["Dallas"]  # the query is stripped


def test_geocode_no_match_is_empty_list(monkeypatch):
    monkeypatch.setattr(tomtom, "geocode", lambda query: [])
    response = Client().get(GEOCODE_URL, {"q": "Nowhereville"})
    assert response.status_code == 200
    assert response.json() == {"results": []}


@pytest.mark.parametrize("query", [None, "", "ab", "  ab  "])
def test_geocode_short_query_is_400(monkeypatch, query):
    def must_not_be_called(_query):
        raise AssertionError("TomTom must not be called for a short query")

    monkeypatch.setattr(tomtom, "geocode", must_not_be_called)
    params = {} if query is None else {"q": query}
    response = Client().get(GEOCODE_URL, params)
    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert error["field"] == "q"


def test_geocode_second_identical_call_uses_the_cache(monkeypatch):
    class FakeResponse:
        status_code = 200

        def json(self):
            return {"results": [{"address": {"freeformAddress": "Denver, CO"}, "position": {"lat": 39.74, "lon": -104.99}}]}

    calls = []

    def fake_get(url, params, busy_message):
        calls.append(url)
        return FakeResponse()

    monkeypatch.setattr(tomtom, "_get", fake_get)
    client = Client()
    first = client.get(GEOCODE_URL, {"q": "Denver"})
    second = client.get(GEOCODE_URL, {"q": "denver "})
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json() == {"results": [{"label": "Denver, CO", "lat": 39.74, "lon": -104.99}]}
    assert len(calls) == 1


def test_geocode_upstream_error_is_502(monkeypatch):
    def failing(query):
        raise UpstreamError("Geocoding service unavailable.")

    monkeypatch.setattr(tomtom, "geocode", failing)
    assert_error(Client().get(GEOCODE_URL, {"q": "Dallas"}), 502, "UPSTREAM_ERROR")


def test_geocode_throttle_31st_request_is_429(monkeypatch):
    monkeypatch.setattr(tomtom, "geocode", lambda query: [])
    client = Client()
    for _ in range(30):
        assert client.get(GEOCODE_URL, {"q": "Dallas"}).status_code == 200
    error = assert_error(client.get(GEOCODE_URL, {"q": "Dallas"}), 429, "RATE_LIMITED")
    assert error["retry_after_s"] >= 1


# ---------------------------------------------------------------------------
# Plan: success
# ---------------------------------------------------------------------------


def test_plan_returns_200_with_all_contract_fields(routes_fake, weather_fake):
    response = post_plan(Client(), plan_body())
    assert response.status_code == 200
    body = response.json()

    assert set(body) == {
        "request", "generated_at", "synthetic_weather", "weather_source", "recommendation", "warnings",
        "routes", "heatmap",
    }
    assert body["weather_source"] == "server"
    request = body["request"]
    assert set(request) == {
        "origin", "destination", "departure_iso", "depart_now", "load_lb", "interval_miles",
        "vehicle_weight_kg", "assumed_tare_kg",
    }
    assert request["origin"] == {"label": "Dallas, TX", "lat": 32.7767, "lon": -96.797}
    assert request["depart_now"] is False
    assert request["load_lb"] == 38000
    assert request["interval_miles"] == 25
    assert request["vehicle_weight_kg"] == 32237  # round(15000 + 38000 * 0.45359237)
    assert request["assumed_tare_kg"] == 15000
    assert body["synthetic_weather"] is False  # settings_test has FAKE_WEATHER = False

    assert set(body["recommendation"]) == {"route_id", "status", "reason"}
    routes = body["routes"]
    assert 1 <= len(routes) <= 3
    assert sum(1 for route in routes if route["recommended"]) == 1
    assert sorted(route["rank"] for route in routes) == list(range(1, len(routes) + 1))
    best = next(route for route in routes if route["rank"] == 1)
    assert body["recommendation"]["route_id"] == best["id"]

    for route in routes:
        assert set(route) == {
            "id", "label", "source", "via", "rank", "recommended", "distance_mi", "duration_s",
            "departure_iso", "rest_s", "arrival_iso", "geometry", "stats", "checkpoints",
        }
        assert set(route["stats"]) == {
            "no_travel_miles", "severe_miles", "high_miles", "moderate_miles", "low_miles",
            "unknown_miles", "avg_risk", "max_risk",
        }
        assert route["checkpoints"]
        for cp in route["checkpoints"]:
            assert set(cp) == {
                "idx", "mile", "segment_miles", "lat", "lon", "eta_iso", "wind_mph", "gust_mph",
                "rain_in_hr", "snow_in_hr", "wind_level", "rain_level", "snow_level", "risk",
                "risk_label", "limiting", "load_rule", "no_data",
            }

    heatmap = body["heatmap"]
    assert heatmap is not None
    assert heatmap["hours"] == 49
    assert len(heatmap["risk"]) == 49
    assert all(len(row) == len(heatmap["cells"]) for row in heatmap["risk"])

    # TomTom got the total vehicle weight and a real departure (not "now").
    call = routes_fake.calls[0]
    assert call["vehicle_weight_kg"] == 32237
    assert call["depart_now"] is False
    assert call["origin"] == (32.7767, -96.797)
    assert call["dest"] == (39.7392, -104.9903)


def test_plan_accepts_offset_departure_and_converts_to_utc(routes_fake, weather_fake):
    local = (now_utc() + timedelta(hours=5)).astimezone(timezone(timedelta(hours=-6))).replace(microsecond=0)
    response = post_plan(Client(), plan_body(departure_iso=local.isoformat()))
    assert response.status_code == 200
    assert response.json()["request"]["departure_iso"] == iso(local.astimezone(timezone.utc))


def test_departure_30_minutes_ago_means_depart_now(routes_fake, weather_fake):
    before = now_utc().replace(microsecond=0)
    response = post_plan(Client(), plan_body(departure_iso=iso(before - timedelta(minutes=30))))
    after = now_utc()
    assert response.status_code == 200
    request = response.json()["request"]
    assert request["depart_now"] is True
    departure = datetime.fromisoformat(request["departure_iso"])
    assert before <= departure <= after  # the server's current time is used
    assert routes_fake.calls[0]["depart_now"] is True
    assert response.json()["heatmap"]["departure_offset_h"] == 0


def test_departure_in_one_minute_means_depart_now_and_in_ten_minutes_does_not(routes_fake, weather_fake):
    client = Client()
    soon = post_plan(client, plan_body(departure_iso=iso(now_utc() + timedelta(minutes=1))))
    later = post_plan(client, plan_body(departure_iso=iso(now_utc() + timedelta(minutes=10))))
    assert soon.json()["request"]["depart_now"] is True
    assert later.json()["request"]["depart_now"] is False


def test_plan_passes_fallback_warnings_with_labels(monkeypatch, weather_fake):
    # TomTom gives 2 routes; every via-waypoint call gives the real midpoint detour,
    # which is different enough to be accepted once.
    def fake_calculate_routes(origin, dest, departure_utc, depart_now, vehicle_weight_kg, via=None, max_alternatives=2):
        if via is None:
            return fixture_routes()[:2]
        return [fixture_routes()[2]]

    monkeypatch.setattr(tomtom, "calculate_routes", fake_calculate_routes)
    response = post_plan(Client(), plan_body())
    assert response.status_code == 200
    body = response.json()
    assert [route["source"] for route in body["routes"]] == ["tomtom", "tomtom", "via_waypoint"]
    assert set(body["routes"][2]["via"]) == {"lat", "lon"}
    assert body["warnings"][0] == "TomTom returned 2 routes; Route C is a detour via a waypoint."


# ---------------------------------------------------------------------------
# Plan: validation errors
# ---------------------------------------------------------------------------


def test_interval_15_is_400(routes_fake, weather_fake):
    error = assert_error(post_plan(Client(), plan_body(interval_miles=15)), 400, "VALIDATION_ERROR")
    assert error["field"] == "interval_miles"
    assert error["message"] == "Choose 10, 25 or 50 miles."
    assert routes_fake.calls == []


@pytest.mark.parametrize("interval", [10, 25, 50])
def test_allowed_intervals(routes_fake, weather_fake, interval):
    response = post_plan(Client(), plan_body(interval_miles=interval))
    assert response.status_code == 200
    assert response.json()["request"]["interval_miles"] == interval


def test_departure_10_days_ahead_is_400(routes_fake, weather_fake):
    body = plan_body(departure_iso=iso(now_utc() + timedelta(days=10)))
    error = assert_error(post_plan(Client(), body), 400, "VALIDATION_ERROR")
    assert error["field"] == "departure_iso"
    assert error["message"] == "Pick a time between now and 7 days ahead (weather forecast limit)."


def test_departure_two_hours_ago_is_400(routes_fake, weather_fake):
    body = plan_body(departure_iso=iso(now_utc() - timedelta(hours=2)))
    error = assert_error(post_plan(Client(), body), 400, "VALIDATION_ERROR")
    assert error["field"] == "departure_iso"


@pytest.mark.parametrize(
    "text",
    [
        "tomorrow",
        "2026-12-01T14:00:00",
        "",
        "0001-01-01T00:00:00+01:00",  # cannot move to UTC (OverflowError)
        "9999-12-31T23:59:59-01:00",  # cannot move to UTC (OverflowError)
    ],
)
def test_bad_or_naive_departure_is_400(routes_fake, weather_fake, text):
    error = assert_error(post_plan(Client(), plan_body(departure_iso=text)), 400, "VALIDATION_ERROR")
    assert error["field"] == "departure_iso"


@pytest.mark.parametrize("load", [0, 80001, -5, 1.5, "heavy"])
def test_bad_load_is_400(routes_fake, weather_fake, load):
    error = assert_error(post_plan(Client(), plan_body(load_lb=load)), 400, "VALIDATION_ERROR")
    assert error["field"] == "load_lb"


@pytest.mark.parametrize(
    "place, field",
    [
        ({"label": "X", "lat": 91, "lon": -96.8}, "origin.lat"),
        ({"label": "X", "lat": 32.7, "lon": -181}, "origin.lon"),
        ({"label": "", "lat": 32.7, "lon": -96.8}, "origin.label"),
        ({"label": "X" * 201, "lat": 32.7, "lon": -96.8}, "origin.label"),
        ({"label": "X", "lat": "nan", "lon": -96.8}, "origin.lat"),
        ({"lat": 32.7, "lon": -96.8}, "origin.label"),
    ],
)
def test_bad_origin_is_400(routes_fake, weather_fake, place, field):
    error = assert_error(post_plan(Client(), plan_body(origin=place)), 400, "VALIDATION_ERROR")
    assert error["field"] == field


def test_origin_and_destination_too_close_is_400(routes_fake, weather_fake):
    near = {"label": "Next door", "lat": 32.7767, "lon": -96.790}  # about 650 m east
    error = assert_error(post_plan(Client(), plan_body(destination=near)), 400, "VALIDATION_ERROR")
    assert error["field"] == "destination"
    assert routes_fake.calls == []


def test_invalid_json_is_400(routes_fake, weather_fake):
    response = Client().post(PLAN_URL, data="{not json", content_type="application/json")
    assert_error(response, 400, "VALIDATION_ERROR")


def test_too_many_weather_points_is_400_on_interval(monkeypatch, routes_fake, weather_fake):
    monkeypatch.setattr(plan, "MAX_LATTICE_POINTS", 5)
    error = assert_error(post_plan(Client(), plan_body(interval_miles=10)), 400, "VALIDATION_ERROR")
    assert error["field"] == "interval_miles"
    assert error["message"].startswith("This trip is too long for 10-mile checkpoints")


# ---------------------------------------------------------------------------
# Plan: throttling and upstream errors
# ---------------------------------------------------------------------------


def test_eleventh_plan_in_a_minute_is_429(routes_fake, weather_fake):
    client = Client()
    for _ in range(10):
        assert post_plan(client, plan_body()).status_code == 200
    response = post_plan(client, plan_body())
    error = assert_error(response, 429, "RATE_LIMITED")
    assert 1 <= error["retry_after_s"] <= 60
    assert error["message"] == f"Too many plans from your network. Try again in {error['retry_after_s']} s."
    assert response["Retry-After"] == str(error["retry_after_s"])


def test_weather_rate_limited_is_503_in_server_mode(settings, monkeypatch, routes_fake):
    settings.WEATHER_SOURCE = "server"

    def busy(points):
        raise RateLimited("Weather service is busy. Try again in 37 s.", retry_after_s=37)

    monkeypatch.setattr(weather, "get_series", busy)
    error = assert_error(post_plan(Client(), plan_body()), 503, "RATE_LIMITED")
    assert error["retry_after_s"] == 37


def test_weather_upstream_error_is_502_in_server_mode(settings, monkeypatch, routes_fake):
    settings.WEATHER_SOURCE = "server"

    def down(points):
        raise UpstreamError("Weather service request failed (timeout or network error).")

    monkeypatch.setattr(weather, "get_series", down)
    assert_error(post_plan(Client(), plan_body()), 502, "UPSTREAM_ERROR")


def test_heatmap_weather_failure_still_returns_the_plan(monkeypatch, routes_fake):
    calls = []

    def busy_after_first_call(points):
        calls.append(points)
        if len(calls) >= 2:  # every heatmap try (0.5, 1.0 and 2.0-degree cells) is refused
            raise RateLimited("busy", retry_after_s=12)
        return fake_get_series(points)

    monkeypatch.setattr(weather, "get_series", busy_after_first_call)
    response = post_plan(Client(), plan_body())
    assert response.status_code == 200
    body = response.json()
    assert body["heatmap"] is None
    assert body["warnings"] == ["Heatmap skipped because the weather limit was close. Plan again in 12 s."]


def test_no_route_is_422(monkeypatch, weather_fake):
    monkeypatch.setattr(tomtom, "calculate_routes", RouteCalls(error=NoRoute("No truck route found between these places.")))
    error = assert_error(post_plan(Client(), plan_body()), 422, "NO_ROUTE")
    assert error["message"] == "No truck route found between these places."


def test_tomtom_rate_limited_is_503(monkeypatch, weather_fake):
    monkeypatch.setattr(
        tomtom, "calculate_routes", RouteCalls(error=RateLimited("Routing service busy, try again shortly.", 30))
    )
    error = assert_error(post_plan(Client(), plan_body()), 503, "RATE_LIMITED")
    assert error["retry_after_s"] == 30


def test_unexpected_exception_is_500_without_traceback(monkeypatch):
    def broken(validated):
        raise ZeroDivisionError("secret internal detail")

    monkeypatch.setattr(plan, "build_plan", broken)
    response = post_plan(Client(), plan_body())
    error = assert_error(response, 500, "INTERNAL")
    assert error["message"] == "Something went wrong."
    text = response.content.decode()
    assert "Traceback" not in text
    assert "secret internal detail" not in text
    assert "ZeroDivisionError" not in text


# ---------------------------------------------------------------------------
# The React app (catch-all route), compression and static file caching
# ---------------------------------------------------------------------------


def test_spa_route_returns_the_collectstatic_index_when_debug_is_off(settings, tmp_path):
    settings.DEBUG = False
    settings.STATIC_ROOT = tmp_path / "staticfiles"
    settings.FRONTEND_DIST = tmp_path / "dist"
    settings.STATIC_ROOT.mkdir()
    settings.FRONTEND_DIST.mkdir()
    (settings.STATIC_ROOT / "index.html").write_text("<html>collected</html>", encoding="utf-8")
    (settings.FRONTEND_DIST / "index.html").write_text("<html>newer build</html>", encoding="utf-8")

    response = Client().get("/some/route")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/html")
    assert response.content == b"<html>collected</html>"  # the same copy WhiteNoise serves assets from


def test_spa_route_reads_frontend_dist_when_debug_is_on(settings, tmp_path):
    settings.DEBUG = True
    settings.STATIC_ROOT = tmp_path / "staticfiles"
    settings.FRONTEND_DIST = tmp_path / "dist"
    settings.FRONTEND_DIST.mkdir()
    (settings.FRONTEND_DIST / "index.html").write_text("<html>dev build</html>", encoding="utf-8")
    assert Client().get("/").content == b"<html>dev build</html>"


def test_spa_route_without_a_build_says_how_to_build(settings, tmp_path):
    settings.DEBUG = False
    settings.STATIC_ROOT = tmp_path / "missing"
    response = Client().get("/")
    assert response.status_code == 503
    assert b"npm run build" in response.content and b"collectstatic" in response.content


def test_unknown_api_path_is_a_json_404_not_the_spa():
    response = Client().get("/api/x")
    error = assert_error(response, 404, "NOT_FOUND")
    assert error["message"]
    assert response["Content-Type"].startswith("application/json")


def test_plan_answer_is_gzipped_when_the_browser_accepts_it(routes_fake, weather_fake):
    response = Client().post(
        PLAN_URL, data=json.dumps(plan_body()), content_type="application/json", HTTP_ACCEPT_ENCODING="gzip, br"
    )
    assert response.status_code == 200
    assert response["Content-Encoding"] == "gzip"


def test_hashed_vite_assets_are_immutable_but_index_is_not():
    from config.settings import is_hashed_asset

    assert is_hashed_asset("", "/static/assets/index-BISNI7tn.js")
    assert is_hashed_asset("", "/static/assets/maplibre-BjQrMoUj.js")
    assert is_hashed_asset("", "/static/assets/index-Ab_c-123.css")
    assert not is_hashed_asset("", "/static/index.html")
    assert not is_hashed_asset("", "/static/favicon.svg")
    assert not is_hashed_asset("", "/static/assets/logo.js")
