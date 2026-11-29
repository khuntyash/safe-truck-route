"""Tests for planner.services.alternatives. No network: tomtom.calculate_routes is replaced by a fake."""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from planner.errors import NoRoute, RateLimited, UpstreamError
from planner.services import alternatives, tomtom
from planner.services.geo import bearing_deg, cumulative_m, haversine_m

FIXTURES = Path(__file__).parent / "fixtures"
DALLAS = (32.7767, -96.7970)
DENVER = (39.7392, -104.9903)
DEPARTURE = datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)
WEIGHT_KG = 32237


def fixture_routes() -> list[dict]:
    data = json.loads((FIXTURES / "tomtom_dallas_denver.json").read_text(encoding="utf-8"))
    return tomtom.parse_response(data)


def synthetic_routes() -> list[dict]:
    """Three clearly different hand-made routes (so the tests do not depend on the fixture content)."""
    west = [(32.78, -96.80), (34.5, -99.5), (36.0, -101.5), (38.0, -103.5), (39.74, -104.99)]
    middle = [(32.78, -96.80), (35.5, -98.0), (37.5, -100.0), (39.0, -102.5), (39.74, -104.99)]
    east = [(32.78, -96.80), (35.5, -97.5), (37.7, -97.3), (38.9, -99.3), (39.74, -104.99)]
    routes = []
    for index, points in enumerate((west, middle, east)):
        routes.append({
            "points": points,
            "progress": [],
            "length_m": cumulative_m(points)[-1],
            "travel_time_s": 45000 + index * 1000,
            "departure_iso": "2026-12-01T14:00:00Z",
            "arrival_iso": "2026-12-02T02:30:00Z",
        })
    return routes


def run(primary):
    return alternatives.ensure_three(primary, DALLAS, DENVER, DEPARTURE, False, WEIGHT_KG)


class FakeCalculate:
    """Stands in for tomtom.calculate_routes. Each answer is a route list or an exception."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, origin, dest, departure_utc, depart_now, vehicle_weight_kg, via=None, max_alternatives=2):
        self.calls.append({"origin": origin, "dest": dest, "via": via, "max_alternatives": max_alternatives,
                           "depart_now": depart_now, "vehicle_weight_kg": vehicle_weight_kg})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def use_fake(monkeypatch, *answers) -> FakeCalculate:
    fake = FakeCalculate(*answers)
    monkeypatch.setattr(tomtom, "calculate_routes", fake)
    return fake


# ---------------------------------------------------------------------------
# overlap
# ---------------------------------------------------------------------------


def test_overlap_of_a_route_with_itself_is_one():
    route = fixture_routes()[0]
    assert alternatives.overlap(route["points"], route["points"]) == 1.0


def test_overlap_with_a_far_away_line_is_zero():
    route = fixture_routes()[0]
    far_away = [(lat + 5.0, lon) for lat, lon in route["points"]]
    assert alternatives.overlap(far_away, route["points"]) == 0.0


def test_overlap_counts_a_shared_half():
    shared = [(35.0, -100.0), (35.0, -99.0)]  # about 91 km going east
    own = [(35.0, -99.0), (36.0, -99.0)]  # about 111 km going north
    candidate = shared + own[1:]
    share = alternatives.overlap(candidate, shared)
    assert 0.4 < share < 0.6


def test_overlap_fills_long_straight_segments():
    # Only 2 points, 111 km apart: the cells in between must still count.
    accepted = [(35.0, -100.0), (36.0, -100.0)]
    candidate = [(35.0, -100.0), (35.5, -100.0), (36.0, -100.0)]
    assert alternatives.overlap(candidate, accepted) == 1.0


def test_small_shift_still_counts_as_the_same_road():
    accepted = [(35.0, -100.0), (36.0, -100.0)]
    shifted = [(35.0, -100.008), (36.0, -100.008)]  # about 700 m to the west
    assert alternatives.overlap(shifted, accepted) == 1.0


# ---------------------------------------------------------------------------
# is_acceptable
# ---------------------------------------------------------------------------


def test_candidate_1_6x_slower_is_rejected():
    routes = synthetic_routes()
    fastest = routes[0]
    candidate = {**routes[2], "travel_time_s": 1.6 * fastest["travel_time_s"]}
    assert alternatives.is_acceptable(candidate, [fastest], fastest["travel_time_s"]) is False


def test_candidate_exactly_1_5x_slower_is_accepted():
    routes = synthetic_routes()
    fastest = routes[0]
    candidate = {**routes[2], "travel_time_s": 1.5 * fastest["travel_time_s"]}
    assert alternatives.is_acceptable(candidate, [fastest], fastest["travel_time_s"]) is True


def test_candidate_that_overlaps_any_accepted_route_is_rejected():
    routes = synthetic_routes()
    copy_of_second = {**routes[1]}
    assert alternatives.is_acceptable(copy_of_second, routes[:2], routes[0]["travel_time_s"]) is False


# ---------------------------------------------------------------------------
# via points
# ---------------------------------------------------------------------------


def test_via_offset_is_clamped():
    # Dallas-Denver is about 1,066 km: 12% is about 128 km -> clamped to 120 km.
    assert alternatives.via_offset_m(DALLAS, DENVER) == 120_000.0
    # About 100 km: 12% is 12 km -> clamped up to 40 km.
    assert alternatives.via_offset_m((35.0, -100.0), (35.9, -100.0)) == 40_000.0
    # About 500 km: 12% is about 60 km, inside the limits.
    start, end = (35.0, -100.0), (39.5, -100.0)
    assert alternatives.via_offset_m(start, end) == pytest.approx(0.12 * haversine_m(start, end))


def test_via_point_is_perpendicular_at_the_offset():
    middle = (36.0, -100.0)
    travel = 0.0  # going north
    right = alternatives.via_point(middle, travel, 90.0, 100_000)
    left = alternatives.via_point(middle, travel, -90.0, 100_000)
    assert haversine_m(middle, right) == pytest.approx(100_000, rel=0.001)
    assert haversine_m(middle, left) == pytest.approx(100_000, rel=0.001)
    assert bearing_deg(middle, right) == pytest.approx(90.0, abs=0.5)
    assert bearing_deg(middle, left) == pytest.approx(270.0, abs=0.5)


# ---------------------------------------------------------------------------
# ensure_three
# ---------------------------------------------------------------------------


def test_three_primary_routes_make_no_extra_calls(monkeypatch):
    fake = use_fake(monkeypatch)
    routes = run(synthetic_routes())
    assert fake.calls == []
    assert len(routes) == 3
    for route in routes:
        assert route["source"] == "tomtom"
        assert route["via"] is None


def test_good_candidate_is_accepted(monkeypatch):
    primary = synthetic_routes()
    detour = primary[2]
    fake = use_fake(monkeypatch, [detour])

    routes = run(primary[:2])

    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["max_alternatives"] == 0
    assert call["origin"] == DALLAS and call["dest"] == DENVER
    assert call["vehicle_weight_kg"] == WEIGHT_KG and call["depart_now"] is False
    assert len(routes) == 3
    assert [route["source"] for route in routes] == ["tomtom", "tomtom", "via_waypoint"]
    assert routes[2]["via"] == {"lat": call["via"][0], "lon": call["via"][1]}
    assert routes[2]["points"] == detour["points"]


def test_straight_line_midpoint_is_halfway():
    middle = alternatives.straight_line_midpoint(DALLAS, DENVER)
    half = haversine_m(DALLAS, DENVER) / 2
    assert haversine_m(DALLAS, middle) == pytest.approx(half, rel=0.001)
    assert haversine_m(middle, DENVER) == pytest.approx(half, rel=0.001)


def test_via_candidates_are_midpoint_then_right_then_left():
    middle, right, left = alternatives.via_candidates(DALLAS, DENVER)
    assert middle == alternatives.straight_line_midpoint(DALLAS, DENVER)
    travel = bearing_deg(DALLAS, DENVER)
    for point, turn in ((right, 90.0), (left, -90.0)):
        assert haversine_m(middle, point) == pytest.approx(120_000, rel=0.002)
        assert bearing_deg(middle, point) == pytest.approx((travel + turn) % 360.0, abs=1.0)


def test_first_call_goes_through_the_straight_line_midpoint(monkeypatch):
    primary = synthetic_routes()
    fake = use_fake(monkeypatch, [primary[2]])
    run(primary[:2])
    assert fake.calls[0]["via"] == alternatives.straight_line_midpoint(DALLAS, DENVER)


def test_one_primary_route_and_two_good_detours(monkeypatch):
    primary = synthetic_routes()
    use_fake(monkeypatch, [primary[1]], [primary[2]])
    routes = run(primary[:1])
    assert [route["source"] for route in routes] == ["tomtom", "via_waypoint", "via_waypoint"]


def test_slow_candidate_is_rejected(monkeypatch):
    primary = synthetic_routes()
    slow = {**primary[2], "travel_time_s": 1.6 * primary[0]["travel_time_s"]}
    fake = use_fake(monkeypatch, [slow], [slow], [slow])
    routes = run(primary[:2])
    assert len(fake.calls) == 3  # midpoint, right, left
    assert len(routes) == 2


def test_no_route_moves_on_to_the_next_via_point(monkeypatch):
    primary = synthetic_routes()
    fake = use_fake(monkeypatch, NoRoute("x"), NoRoute("x"), NoRoute("x"))
    routes = run(primary[:2])
    assert len(fake.calls) == 3  # at most 3 extra calls
    assert [call["via"] for call in fake.calls] == alternatives.via_candidates(DALLAS, DENVER)
    assert len(routes) == 2


def test_route_found_after_a_no_route_is_used(monkeypatch):
    primary = synthetic_routes()
    fake = use_fake(monkeypatch, NoRoute("x"), [primary[2]])
    routes = run(primary[:2])
    assert len(fake.calls) == 2
    assert routes[2]["via"] == {"lat": fake.calls[1]["via"][0], "lon": fake.calls[1]["via"][1]}


def test_real_dallas_denver_routes_overlap_check():
    """With the real 2-route TomTom fixture, a copy of route A is rejected and the fixture's routes are distinct."""
    routes = fixture_routes()
    fastest_time = min(route["travel_time_s"] for route in routes)
    assert alternatives.is_acceptable(routes[0], routes, fastest_time) is False
    assert alternatives.overlap(routes[1]["points"], routes[0]["points"]) < alternatives.MAX_OVERLAP


@pytest.mark.parametrize("error", [UpstreamError("Routing service unavailable."), RateLimited("busy")])
def test_fallback_errors_do_not_fail_the_plan(monkeypatch, error):
    primary = synthetic_routes()
    fake = use_fake(monkeypatch, error)
    routes = run(primary[:2])
    assert len(fake.calls) == 1  # we stop trying after an error
    assert len(routes) == 2


def test_single_route_and_failing_fallback_returns_one_route(monkeypatch):
    primary = synthetic_routes()
    use_fake(monkeypatch, UpstreamError("down"))
    routes = run(primary[:1])
    assert len(routes) == 1


def test_primary_routes_are_not_changed(monkeypatch):
    primary = synthetic_routes()
    use_fake(monkeypatch, [primary[2]])
    run(primary[:2])
    assert "source" not in primary[0]
    assert "via" not in primary[2]
