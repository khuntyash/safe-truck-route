"""Tests for planner.services.tomtom. No network: the HTTP session is replaced by a fake."""

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

from planner.errors import NoRoute, RateLimited, UpstreamError
from planner.services import tomtom

FIXTURES = Path(__file__).parent / "fixtures"
DALLAS = (32.7767, -96.7970)
DENVER = (39.7392, -104.9903)
AMARILLO = (35.2220, -101.8313)
DEPARTURE = datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)
WEIGHT_KG = 32237


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Fake HTTP session
# ---------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status_code: int, body=None):
        self.status_code = status_code
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no JSON body")
        return self._body


class FakeSession:
    """Returns the queued answers in order (a FakeResponse, or an exception to raise)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def no_sleep(monkeypatch):
    """Replace time.sleep so the 429 backoff runs instantly; record the waits."""
    waits = []
    monkeypatch.setattr(tomtom.time, "sleep", lambda seconds: waits.append(seconds))
    return waits


def use_session(monkeypatch, *answers) -> FakeSession:
    session = FakeSession(*answers)
    monkeypatch.setattr(tomtom, "_session", session)
    return session


def call_routes(**overrides):
    args = {
        "origin": DALLAS,
        "dest": DENVER,
        "departure_utc": DEPARTURE,
        "depart_now": False,
        "vehicle_weight_kg": WEIGHT_KG,
    }
    args.update(overrides)
    return tomtom.calculate_routes(**args)


def param_values(params, name):
    return [value for key, value in params if key == name]


# ---------------------------------------------------------------------------
# parse_route / parse_response on the fixtures
# ---------------------------------------------------------------------------


def leg_point_lists(route_json):
    lists = []
    for leg in route_json["legs"]:
        lists.append([(p["latitude"], p["longitude"]) for p in leg["points"]])
    return lists


def test_parse_response_dallas_denver_fixture():
    data = load_fixture("tomtom_dallas_denver.json")
    routes = tomtom.parse_response(data)
    assert len(routes) == len(data["routes"])
    assert len(routes) >= 1

    for raw, route in zip(data["routes"], routes):
        legs = leg_point_lists(raw)
        assert route["points"][0] == legs[0][0]
        assert route["points"][-1] == legs[-1][-1]
        assert route["length_m"] == float(raw["summary"]["lengthInMeters"])
        assert route["travel_time_s"] == raw["summary"]["travelTimeInSeconds"]
        assert route["departure_iso"].endswith("Z")
        assert route["arrival_iso"].endswith("Z")
        # progress is present and indexes the chosen point list exactly
        assert route["progress"]
        assert route["progress"][0]["pointIndex"] == 0
        assert route["progress"][-1]["pointIndex"] == len(route["points"]) - 1
        assert route["progress"][-1]["travelTimeInSeconds"] == route["travel_time_s"]
        last_distance = route["progress"][-1]["distanceInMeters"]
        assert abs(last_distance - route["length_m"]) <= 0.01 * route["length_m"]


def test_real_dallas_denver_fixture_is_parsed_in_utc():
    """The saved real TomTom answer: 2 truck routes, times given with a -06:00 offset."""
    routes = tomtom.parse_response(load_fixture("tomtom_dallas_denver.json"))
    assert len(routes) == 2
    for route in routes:
        assert route["departure_iso"].endswith("Z")
        assert route["arrival_iso"].endswith("Z")
        # progress is sparse (about one entry every few km), but it ends on the last point
        assert len(route["progress"]) < len(route["points"])
        assert route["progress"][-1]["pointIndex"] == len(route["points"]) - 1
    assert routes[0]["travel_time_s"] == min(route["travel_time_s"] for route in routes)


def test_real_via_fixture_keeps_the_shared_join_point():
    """With a via point TomTom repeats the join point and pointIndex counts it twice."""
    data = load_fixture("tomtom_via.json")
    legs = data["routes"][0]["legs"]
    assert legs[0]["points"][-1] == legs[1]["points"][0]
    route = tomtom.parse_response(data)[0]
    concatenated = sum(len(leg["points"]) for leg in legs)
    assert len(route["points"]) == concatenated
    assert route["progress"][-1]["pointIndex"] == concatenated - 1


def test_parse_via_fixture_joins_two_legs():
    data = load_fixture("tomtom_via.json")
    raw = data["routes"][0]
    legs = leg_point_lists(raw)
    assert len(legs) == 2

    route = tomtom.parse_route(raw)
    concatenated = legs[0] + legs[1]
    deduplicated = legs[0] + (legs[1][1:] if legs[1][0] == legs[0][-1] else legs[1])
    assert route["points"] in (concatenated, deduplicated)
    assert route["progress"][-1]["pointIndex"] == len(route["points"]) - 1
    assert route["points"][0] == legs[0][0]
    assert route["points"][-1] == legs[1][-1]
    assert route["length_m"] == float(raw["summary"]["lengthInMeters"])

    if data.get("_synthetic"):
        # synthetic fixture: legs share the join point and progress counts it once
        assert legs[0][-1] == legs[1][0]
        assert len(route["points"]) == len(legs[0]) + len(legs[1]) - 1


# ---------------------------------------------------------------------------
# parse_route on small hand-made routes
# ---------------------------------------------------------------------------


LEG_1 = [(32.0, -97.0), (32.5, -97.5), (33.0, -98.0)]
LEG_2 = [(33.0, -98.0), (33.5, -98.5), (34.0, -99.0)]  # starts with the last point of LEG_1


def make_route(legs, progress=None, departure="2026-12-01T08:00:00-06:00", arrival="2026-12-01T12:00:00-07:00"):
    route = {
        "summary": {
            "lengthInMeters": 250000,
            "travelTimeInSeconds": 9000,
            "trafficDelayInSeconds": 0,
            "departureTime": departure,
            "arrivalTime": arrival,
        },
        "legs": [{"points": [{"latitude": lat, "longitude": lon} for lat, lon in leg]} for leg in legs],
    }
    if progress is not None:
        route["progress"] = progress
    return route


def progress_for(count, with_distance=True):
    entries = []
    for i in range(count):
        entry = {"pointIndex": i, "travelTimeInSeconds": i * 100}
        if with_distance:
            entry["distanceInMeters"] = i * 1000
        entries.append(entry)
    return entries


def test_progress_counting_deduplicated_list_drops_repeated_join_point():
    route = tomtom.parse_route(make_route([LEG_1, LEG_2], progress_for(5)))
    assert route["points"] == LEG_1 + LEG_2[1:]
    assert len(route["points"]) == 5


def test_progress_counting_concatenated_list_keeps_all_points():
    route = tomtom.parse_route(make_route([LEG_1, LEG_2], progress_for(6)))
    assert route["points"] == LEG_1 + LEG_2
    assert len(route["points"]) == 6


def test_missing_progress_uses_deduplicated_list():
    route = tomtom.parse_route(make_route([LEG_1, LEG_2]))
    assert route["points"] == LEG_1 + LEG_2[1:]
    assert route["progress"] == []


def test_legs_that_do_not_share_a_point_are_simply_joined():
    other_leg = [(33.1, -98.1), (34.0, -99.0)]
    route = tomtom.parse_route(make_route([LEG_1, other_leg], progress_for(5)))
    assert route["points"] == LEG_1 + other_leg


def test_progress_without_distance_in_meters_works():
    route = tomtom.parse_route(make_route([LEG_1], progress_for(3, with_distance=False)))
    assert route["progress"] == [
        {"pointIndex": 0, "travelTimeInSeconds": 0},
        {"pointIndex": 1, "travelTimeInSeconds": 100},
        {"pointIndex": 2, "travelTimeInSeconds": 200},
    ]


def test_parse_route_returns_exact_interface_and_utc_times():
    route = tomtom.parse_route(make_route([LEG_1], progress_for(3)))
    assert set(route) == {"points", "progress", "length_m", "travel_time_s", "departure_iso", "arrival_iso"}
    assert route["length_m"] == 250000.0
    assert route["travel_time_s"] == 9000
    assert route["departure_iso"] == "2026-12-01T14:00:00Z"
    assert route["arrival_iso"] == "2026-12-01T19:00:00Z"


def test_progress_that_matches_no_point_list_is_trimmed_to_valid_indexes():
    progress = progress_for(3) + [{"pointIndex": 9, "travelTimeInSeconds": 900, "distanceInMeters": 9000}]
    route = tomtom.parse_route(make_route([LEG_1], progress))
    assert route["points"] == LEG_1
    assert [entry["pointIndex"] for entry in route["progress"]] == [0, 1, 2]


def test_malformed_route_raises_upstream_error():
    with pytest.raises(UpstreamError):
        tomtom.parse_route({"legs": []})
    with pytest.raises(UpstreamError):
        tomtom.parse_route(make_route([[(32.0, -97.0)]]))


# ---------------------------------------------------------------------------
# calculate_routes: request shape
# ---------------------------------------------------------------------------


def test_request_url_and_params(monkeypatch):
    session = use_session(monkeypatch, FakeResponse(200, load_fixture("tomtom_dallas_denver.json")))
    routes = call_routes()

    assert len(routes) == len(load_fixture("tomtom_dallas_denver.json")["routes"])
    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["url"] == (
        "https://api.tomtom.com/routing/1/calculateRoute/32.776700,-96.797000:39.739200,-104.990300/json"
    )
    assert call["timeout"] == 20
    params = call["params"]
    assert param_values(params, "key") == ["test-key-not-real"]
    assert param_values(params, "maxAlternatives") == ["2"]
    assert param_values(params, "alternativeType") == ["anyRoute"]
    assert param_values(params, "travelMode") == ["truck"]
    assert param_values(params, "vehicleCommercial") == ["true"]
    assert param_values(params, "vehicleWeight") == ["32237"]
    assert param_values(params, "routeType") == ["fastest"]
    assert param_values(params, "routeRepresentation") == ["polyline"]
    assert param_values(params, "departAt") == ["2026-12-01T14:00:00+00:00"]


def test_extended_route_representation_is_sent_twice(monkeypatch):
    session = use_session(monkeypatch, FakeResponse(200, load_fixture("tomtom_dallas_denver.json")))
    call_routes()
    assert param_values(session.calls[0]["params"], "extendedRouteRepresentation") == ["distance", "travelTime"]


def test_depart_at_formatting():
    assert tomtom.format_depart_at(DEPARTURE, depart_now=True) == "now"
    assert tomtom.format_depart_at(DEPARTURE, depart_now=False) == "2026-12-01T14:00:00+00:00"
    # a non-UTC aware time is converted to UTC
    central = DEPARTURE.astimezone(timezone(timedelta(hours=-6)))
    assert tomtom.format_depart_at(central, depart_now=False) == "2026-12-01T14:00:00+00:00"


def test_depart_now_sends_the_word_now(monkeypatch):
    session = use_session(monkeypatch, FakeResponse(200, load_fixture("tomtom_dallas_denver.json")))
    call_routes(depart_now=True)
    assert param_values(session.calls[0]["params"], "departAt") == ["now"]


def test_via_point_and_no_alternatives(monkeypatch):
    session = use_session(monkeypatch, FakeResponse(200, load_fixture("tomtom_via.json")))
    routes = call_routes(via=AMARILLO, max_alternatives=0)
    assert len(routes) == 1
    call = session.calls[0]
    assert "/32.776700,-96.797000:35.222000,-101.831300:39.739200,-104.990300/json" in call["url"]
    assert param_values(call["params"], "maxAlternatives") == ["0"]
    assert param_values(call["params"], "alternativeType") == []


# ---------------------------------------------------------------------------
# calculate_routes: status codes and errors
# ---------------------------------------------------------------------------


def test_403_raises_upstream_error_without_url(monkeypatch):
    use_session(monkeypatch, FakeResponse(403, {"detailedError": {"code": "Forbidden"}}))
    with pytest.raises(UpstreamError) as info:
        call_routes()
    assert info.value.message == "Routing service unavailable."
    assert "key" not in str(info.value)
    assert "http" not in str(info.value)


def test_500_raises_upstream_error(monkeypatch):
    use_session(monkeypatch, FakeResponse(500))
    with pytest.raises(UpstreamError):
        call_routes()


def test_429_four_times_raises_rate_limited(monkeypatch, no_sleep):
    session = use_session(monkeypatch, *[FakeResponse(429) for _ in range(4)])
    with pytest.raises(RateLimited) as info:
        call_routes()
    assert len(session.calls) == 4
    assert no_sleep == [1, 2, 4]
    assert info.value.retry_after_s == 30


def test_429_then_200_succeeds(monkeypatch, no_sleep):
    session = use_session(
        monkeypatch, FakeResponse(429), FakeResponse(200, load_fixture("tomtom_dallas_denver.json"))
    )
    routes = call_routes()
    assert routes
    assert len(session.calls) == 2
    assert no_sleep == [1]


@pytest.mark.parametrize(
    "body",
    [
        {"detailedError": {"code": "NO_ROUTE_FOUND", "message": "No route found."}},
        {
            "formatVersion": "0.0.12",
            "error": {"description": "Engine error while executing route request: NO_ROUTE_FOUND"},
        },
        {"error": {"code": "NO_ROUTE_FOUND"}},
        {"detailedError": {"code": "BAD_INPUT", "details": [{"code": "NO_ROUTE_FOUND"}]}},
    ],
)
def test_no_route_found_raises_no_route(monkeypatch, body):
    use_session(monkeypatch, FakeResponse(400, body))
    with pytest.raises(NoRoute) as info:
        call_routes()
    assert info.value.message == "No truck route found between these places."


def test_other_400_raises_upstream_error(monkeypatch):
    use_session(monkeypatch, FakeResponse(400, {"detailedError": {"code": "INVALID_REQUEST"}}))
    with pytest.raises(UpstreamError):
        call_routes()


def test_200_without_routes_raises_no_route(monkeypatch):
    use_session(monkeypatch, FakeResponse(200, {"formatVersion": "0.0.12", "routes": []}))
    with pytest.raises(NoRoute):
        call_routes()


def test_200_with_bad_json_raises_upstream_error(monkeypatch):
    use_session(monkeypatch, FakeResponse(200))
    with pytest.raises(UpstreamError):
        call_routes()


@pytest.mark.parametrize("error_class", [requests.ConnectionError, requests.Timeout])
def test_network_error_never_leaks_the_key(monkeypatch, caplog, error_class):
    caplog.set_level(logging.DEBUG)
    leaky = error_class(
        "Max retries exceeded with url: /routing/1/calculateRoute/1,2:3,4/json?key=SECRET123&travelMode=truck"
    )
    use_session(monkeypatch, leaky)
    with pytest.raises(UpstreamError) as info:
        call_routes()
    assert info.value.message == "TomTom request failed (timeout or network error)"
    assert "SECRET123" not in str(info.value)
    assert "SECRET123" not in repr(info.value)
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True
    assert "SECRET123" not in caplog.text


def test_missing_key_raises_without_network(monkeypatch, settings):
    settings.TOMTOM_API_KEY = ""
    session = use_session(monkeypatch)
    with pytest.raises(UpstreamError) as info:
        call_routes()
    assert info.value.message == "Routing is not configured on the server."
    assert session.calls == []


# ---------------------------------------------------------------------------
# calculate_routes: cache
# ---------------------------------------------------------------------------


def test_cache_hit_makes_no_second_http_call(monkeypatch):
    session = use_session(monkeypatch, FakeResponse(200, load_fixture("tomtom_dallas_denver.json")))
    first = call_routes()
    second = call_routes()
    assert len(session.calls) == 1
    assert second == first


def test_cache_key_contains_via_and_alternatives(monkeypatch):
    session = use_session(
        monkeypatch,
        FakeResponse(200, load_fixture("tomtom_dallas_denver.json")),
        FakeResponse(200, load_fixture("tomtom_via.json")),
    )
    call_routes()
    call_routes(via=AMARILLO, max_alternatives=0)
    assert len(session.calls) == 2


def test_route_cache_key_format():
    key = tomtom.route_cache_key(DALLAS, DENVER, DEPARTURE, False, WEIGHT_KG, None, 2)
    assert key == "route:32.777:-96.797:39.739:-104.990:2026120114:32237:direct:alt2"
    via_key = tomtom.route_cache_key(DALLAS, DENVER, DEPARTURE, False, WEIGHT_KG, AMARILLO, 0)
    assert via_key.endswith(":via35.222,-101.831:alt0")
    now_key = tomtom.route_cache_key(DALLAS, DENVER, DEPARTURE, True, WEIGHT_KG, None, 2)
    assert ":now:" in now_key
    assert " " not in key + via_key + now_key


def test_errors_are_not_cached(monkeypatch):
    session = use_session(
        monkeypatch, FakeResponse(500), FakeResponse(200, load_fixture("tomtom_dallas_denver.json"))
    )
    with pytest.raises(UpstreamError):
        call_routes()
    assert call_routes()
    assert len(session.calls) == 2


# ---------------------------------------------------------------------------
# geocode
# ---------------------------------------------------------------------------


GEOCODE_BODY = {
    "summary": {"query": "denver co", "numResults": 2},
    "results": [
        {
            "type": "Geography",
            "address": {
                "municipality": "Denver",
                "countrySubdivision": "CO",
                "freeformAddress": "Denver, CO",
            },
            "position": {"lat": 39.74001, "lon": -104.99202},
        },
        {
            "type": "Geography",
            "address": {"municipality": "Denver City", "countrySubdivision": "TX"},
            "position": {"lat": 32.96429, "lon": -102.82905},
        },
        {"type": "Geography", "address": {"freeformAddress": "No position"}},
    ],
}


def test_geocode_parses_labels_and_positions(monkeypatch):
    session = use_session(monkeypatch, FakeResponse(200, GEOCODE_BODY))
    results = tomtom.geocode("  Denver, CO ")
    assert results == [
        {"label": "Denver, CO", "lat": 39.74001, "lon": -104.99202},
        {"label": "Denver City, TX", "lat": 32.96429, "lon": -102.82905},
    ]
    call = session.calls[0]
    assert call["url"] == "https://api.tomtom.com/search/2/geocode/Denver%2C%20CO.json"
    assert param_values(call["params"], "countrySet") == []  # worldwide search
    assert param_values(call["params"], "limit") == ["5"]
    assert param_values(call["params"], "typeahead") == []
    assert call["timeout"] == 20


def test_geocode_empty_result(monkeypatch):
    use_session(monkeypatch, FakeResponse(200, {"summary": {"numResults": 0}, "results": []}))
    assert tomtom.geocode("Nowhereville") == []


def test_geocode_cache_hit_ignores_case_and_spaces(monkeypatch):
    session = use_session(monkeypatch, FakeResponse(200, GEOCODE_BODY))
    first = tomtom.geocode("Denver, CO")
    second = tomtom.geocode("  denver, co  ")
    assert first == second
    assert len(session.calls) == 1


def test_geocode_cache_key_is_safe():
    key = tomtom.geocode_cache_key("  Denver, CO ")
    assert key == tomtom.geocode_cache_key("denver, co")
    assert key.startswith("geo:")
    assert " " not in key and "," not in key


def test_geocode_errors(monkeypatch, no_sleep):
    use_session(monkeypatch, FakeResponse(403))
    with pytest.raises(UpstreamError):
        tomtom.geocode("Denver")

    use_session(monkeypatch, *[FakeResponse(429) for _ in range(4)])
    with pytest.raises(RateLimited):
        tomtom.geocode("Denver")


def test_geocode_network_error_never_leaks_the_key(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    use_session(monkeypatch, requests.ConnectionError("url: /search/2/geocode/x.json?key=SECRET123"))
    with pytest.raises(UpstreamError) as info:
        tomtom.geocode("Denver")
    assert "SECRET123" not in str(info.value)
    assert "SECRET123" not in caplog.text


def test_geocode_missing_key_raises_without_network(monkeypatch, settings):
    settings.TOMTOM_API_KEY = ""
    session = use_session(monkeypatch)
    with pytest.raises(UpstreamError):
        tomtom.geocode("Denver")
    assert session.calls == []


def test_parse_geocode_skips_a_repeated_label():
    body = {"results": [
        {"address": {"freeformAddress": "Denver, CO"}, "position": {"lat": 39.7385, "lon": -104.9849}},
        {"address": {"freeformAddress": "Denver, CO"}, "position": {"lat": 39.7385, "lon": -104.9849}},
        {"address": {"freeformAddress": "Downtown Denver, Denver, CO"}, "position": {"lat": 39.7495, "lon": -104.9954}},
    ]}
    assert [place["label"] for place in tomtom.parse_geocode(body)] == ["Denver, CO", "Downtown Denver, Denver, CO"]


# ---------------------------------------------------------------------------
# Daily cap on TomTom calls
# ---------------------------------------------------------------------------


def test_daily_cap_stops_calls_before_any_http(monkeypatch):
    monkeypatch.setattr(tomtom, "DAILY_CALL_LIMIT", 2)
    session = use_session(monkeypatch, FakeResponse(200, GEOCODE_BODY), FakeResponse(200, GEOCODE_BODY))
    tomtom.geocode("Denver")
    tomtom.geocode("Dallas")
    with pytest.raises(RateLimited) as info:
        tomtom.geocode("Austin")
    assert len(session.calls) == 2  # the third call never reached TomTom
    assert 1 <= info.value.retry_after_s <= 86400
    assert info.value.message.startswith("The free daily routing limit of this demo is used up.")


def test_cached_answers_do_not_count_against_the_daily_cap(monkeypatch):
    monkeypatch.setattr(tomtom, "DAILY_CALL_LIMIT", 1)
    use_session(monkeypatch, FakeResponse(200, GEOCODE_BODY))
    first = tomtom.geocode("Denver")
    assert tomtom.geocode("Denver") == first  # from the cache, no new call


def test_each_429_retry_counts_as_a_call(monkeypatch, no_sleep):
    monkeypatch.setattr(tomtom, "DAILY_CALL_LIMIT", 2)
    session = use_session(monkeypatch, FakeResponse(429), FakeResponse(429), FakeResponse(200, GEOCODE_BODY))
    with pytest.raises(RateLimited) as info:
        tomtom.geocode("Denver")
    assert len(session.calls) == 2
    assert info.value.message.startswith("The free daily routing limit")
