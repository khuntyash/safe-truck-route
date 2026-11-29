"""Tests for plan.assemble_plan (pure) with the fixture routes and fake weather."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from planner.errors import PlanValidationError, RateLimited, UpstreamError
from planner.services import fake_weather, heatmap, plan, tomtom
from planner.services.checkpoints import rest_seconds
from planner.services.geo import haversine_m, snap
from planner.services.risk import classify, recommendation_reason
from planner.services.hour_pick import pick_values

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 1, 10, 20, 30, tzinfo=timezone.utc)
DEPARTURE = datetime(2026, 12, 1, 13, 0, 0, tzinfo=timezone.utc)
DAY_START = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp())

ROUTE_KEYS = {
    "id", "label", "source", "via", "rank", "recommended", "distance_mi", "duration_s",
    "departure_iso", "rest_s", "arrival_iso", "geometry", "stats", "checkpoints",
}
STATS_KEYS = {
    "no_travel_miles", "severe_miles", "high_miles", "moderate_miles", "low_miles",
    "unknown_miles", "avg_risk", "max_risk",
}
CHECKPOINT_KEYS = {
    "idx", "mile", "segment_miles", "lat", "lon", "eta_iso", "wind_mph", "gust_mph",
    "rain_in_hr", "snow_in_hr", "wind_level", "rain_level", "snow_level", "risk",
    "risk_label", "limiting", "load_rule", "no_data",
}
HEATMAP_KEYS = {
    "cell_deg", "start_iso", "window_start", "hours", "departure_offset_h", "cells", "risk", "wind", "rain", "snow",
}
DETOUR_WARNING = "TomTom returned 2 routes; Route C is a detour via a waypoint."


def parse_iso(text):
    return datetime.fromisoformat(text)


def load_fixture(name):
    return tomtom.parse_response(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def fixture_routes(name=None):
    """Real TomTom answers: by default the 2 Dallas-Denver routes plus the midpoint detour as a third route."""
    if name is not None:
        return [{**route, "source": "tomtom", "via": None} for route in load_fixture(name)]
    routes = [{**route, "source": "tomtom", "via": None} for route in load_fixture("tomtom_dallas_denver.json")]
    detour = load_fixture("tomtom_dallas_denver_detour.json")[0]
    routes.append({**detour, "source": "via_waypoint", "via": {"lat": 36.3277, "lon": -100.7106}})
    return routes


def fake_series_for(points):
    return {point: fake_weather.series(point[0], point[1], DAY_START, 240) for point in points}


def make_req(**changes):
    req = {
        "origin": {"label": "Dallas, TX", "lat": 32.7767, "lon": -96.797},
        "destination": {"label": "Denver, CO", "lat": 39.7392, "lon": -104.9903},
        "departure_utc": DEPARTURE,
        "depart_now": False,
        "load_lb": 42000,
        "interval_miles": 25,
        "vehicle_weight_kg": 34051,
        "assumed_tare_kg": 15000,
        "synthetic_weather": True,
    }
    req.update(changes)
    return req


class BudgetSeriesFor:
    """A series_for with a weather budget, like weather.get_series: it refuses
    (RateLimited, before any fetch) a call that would go over the limit."""

    def __init__(self, limit):
        self.limit = limit
        self.used = 0
        self.calls = []

    def __call__(self, points):
        self.calls.append(list(points))
        if self.used + len(points) > self.limit:
            raise RateLimited("busy", retry_after_s=21)
        self.used += len(points)
        return fake_series_for(points)


class CountingSeriesFor:
    """A series_for that records each call and can fail on a chosen call."""

    def __init__(self, fail_on_call=None, error=None):
        self.calls = []
        self.fail_on_call = fail_on_call
        self.error = error

    def __call__(self, points):
        self.calls.append(list(points))
        if self.fail_on_call == len(self.calls):
            raise self.error
        return fake_series_for(points)


@pytest.fixture(scope="module")
def result():
    return plan.assemble_plan(make_req(), fixture_routes(), fake_series_for, NOW)


# ---------------------------------------------------------------------------
# Shape of the response
# ---------------------------------------------------------------------------


def test_top_level_and_request_echo(result):
    assert set(result) == {
        "request", "generated_at", "synthetic_weather", "weather_source", "recommendation", "warnings",
        "routes", "heatmap",
    }
    assert result["request"] == {
        "origin": {"label": "Dallas, TX", "lat": 32.7767, "lon": -96.797},
        "destination": {"label": "Denver, CO", "lat": 39.7392, "lon": -104.9903},
        "departure_iso": "2026-12-01T13:00:00Z",
        "depart_now": False,
        "load_lb": 42000,
        "interval_miles": 25,
        "vehicle_weight_kg": 34051,
        "assumed_tare_kg": 15000,
    }
    assert result["generated_at"] == "2026-12-01T10:20:30Z"
    assert result["synthetic_weather"] is True
    assert result["weather_source"] == "synthetic"  # req has no weather_source, so synthetic_weather decides
    assert result["warnings"] == [DETOUR_WARNING]


def test_every_route_and_checkpoint_has_the_contract_fields(result):
    assert len(result["routes"]) == 3
    for route in result["routes"]:
        assert set(route) == ROUTE_KEYS
        assert set(route["stats"]) == STATS_KEYS
        assert route["geometry"]["type"] == "LineString"
        if route["source"] == "tomtom":
            assert route["via"] is None
        else:
            assert route["source"] == "via_waypoint"
            assert set(route["via"]) == {"lat", "lon"}
        for cp in route["checkpoints"]:
            assert set(cp) == CHECKPOINT_KEYS


def test_routes_are_in_id_order_with_labels(result):
    assert [route["id"] for route in result["routes"]] == [0, 1, 2]
    assert [route["label"] for route in result["routes"]] == ["Route A", "Route B", "Route C"]


def test_all_times_are_utc_z_without_microseconds(result):
    texts = [result["generated_at"], result["request"]["departure_iso"], result["heatmap"]["start_iso"]]
    for route in result["routes"]:
        texts += [route["departure_iso"], route["arrival_iso"]]
        texts += [cp["eta_iso"] for cp in route["checkpoints"]]
    for text in texts:
        assert text.endswith("Z") and "." not in text and len(text) == 20


# ---------------------------------------------------------------------------
# Ranking and recommendation
# ---------------------------------------------------------------------------


def test_exactly_one_recommended_and_ranks_1_to_n(result):
    routes = result["routes"]
    assert sum(1 for route in routes if route["recommended"]) == 1
    assert sorted(route["rank"] for route in routes) == [1, 2, 3]
    best = next(route for route in routes if route["rank"] == 1)
    assert best["recommended"] is True
    assert result["recommendation"]["route_id"] == best["id"]


def test_reason_and_status_compare_with_the_rank_2_route(result):
    routes = result["routes"]
    best = next(route for route in routes if route["rank"] == 1)
    second = next(route for route in routes if route["rank"] == 2)
    assert result["recommendation"]["reason"] == recommendation_reason(best, second)
    assert result["recommendation"]["status"] in ("ok", "caution", "no_safe_route")


def test_single_route_reason():
    out = plan.assemble_plan(make_req(), fixture_routes()[:1], fake_series_for, NOW)
    assert out["routes"][0]["rank"] == 1
    assert out["routes"][0]["recommended"] is True
    assert out["recommendation"]["route_id"] == 0
    assert out["recommendation"]["reason"].startswith("Only route available.")


# ---------------------------------------------------------------------------
# Distances, segments and ETAs
# ---------------------------------------------------------------------------


def test_segment_miles_add_up_to_route_distance(result):
    # Each value is rounded to 1 decimal. Only the last two segments are not a
    # whole multiple of 0.1 (each can be off by up to 0.05), and distance_mi can
    # be off by up to 0.05 too, so the sum can differ by up to 0.15.
    for route in result["routes"]:
        total = sum(cp["segment_miles"] for cp in route["checkpoints"])
        assert total == pytest.approx(route["distance_mi"], abs=0.15 + 1e-9)


def test_distances_have_one_decimal(result):
    """Distances are in miles, rounded to 1 decimal."""
    for route in result["routes"]:
        assert route["distance_mi"] == round(route["distance_mi"], 1)
        for cp in route["checkpoints"]:
            assert cp["segment_miles"] == round(cp["segment_miles"], 1)
            assert cp["mile"] == round(cp["mile"], 1)


def test_distance_matches_tomtom_length(result):
    for route, parsed in zip(result["routes"], fixture_routes()):
        assert route["distance_mi"] == pytest.approx(parsed["length_m"] / 1609.344, abs=0.05)
        assert route["duration_s"] == parsed["travel_time_s"]


def test_checkpoints_every_25_miles_from_0_to_the_end(result):
    for route in result["routes"]:
        miles = [cp["mile"] for cp in route["checkpoints"]]
        assert miles[0] == 0.0
        assert miles[-1] == route["distance_mi"]
        for k, mile in enumerate(miles[:-1]):
            assert mile == 25.0 * k
        assert [cp["idx"] for cp in route["checkpoints"]] == list(range(len(miles)))


def test_etas_are_inside_departure_and_arrival(result):
    for route in result["routes"]:
        departure = parse_iso(route["departure_iso"])
        arrival = parse_iso(route["arrival_iso"])
        assert departure == DEPARTURE
        assert route["rest_s"] == round(rest_seconds(route["duration_s"]))
        assert arrival == DEPARTURE + timedelta(seconds=route["duration_s"] + route["rest_s"])
        etas = [parse_iso(cp["eta_iso"]) for cp in route["checkpoints"]]
        assert etas[0] == departure
        assert etas[-1] == arrival
        for earlier, later in zip(etas, etas[1:]):
            assert earlier <= later
        for eta in etas:
            assert departure <= eta <= arrival


def test_etas_include_the_drivers_rest_breaks(result):
    """Every Dallas-Denver route is more than 11 h of driving, so it has one 10 h 30 min rest."""
    for route in result["routes"]:
        assert 11 * 3600 < route["duration_s"] < 19 * 3600
        assert route["rest_s"] == 10 * 3600 + 30 * 60
        departure = parse_iso(route["departure_iso"])
        last_gap = None
        for earlier, later in zip(route["checkpoints"], route["checkpoints"][1:]):
            gap = parse_iso(later["eta_iso"]) - parse_iso(earlier["eta_iso"])
            if last_gap is None or gap > last_gap:
                last_gap = gap
        # The longest gap between two checkpoints holds the 10-hour rest.
        assert last_gap > timedelta(hours=10)
        assert parse_iso(route["checkpoints"][-1]["eta_iso"]) - departure == timedelta(
            seconds=route["duration_s"] + route["rest_s"]
        )


def test_ranking_uses_driving_time_not_time_with_rests(result):
    by_rank = sorted(result["routes"], key=lambda route: route["rank"])
    for better, worse in zip(by_rank, by_rank[1:]):
        if better["stats"] == worse["stats"]:
            assert better["duration_s"] <= worse["duration_s"]


def test_departure_with_microseconds_is_shown_in_whole_seconds():
    req = make_req(departure_utc=DEPARTURE + timedelta(microseconds=600_000), depart_now=True)
    out = plan.assemble_plan(req, fixture_routes()[:1], fake_series_for, NOW)
    assert out["request"]["departure_iso"] == "2026-12-01T13:00:01Z"
    assert out["request"]["depart_now"] is True
    assert out["routes"][0]["checkpoints"][0]["eta_iso"] == "2026-12-01T13:00:01Z"


def test_geometry_is_lon_lat_and_simplified(result):
    for route, parsed in zip(result["routes"], fixture_routes()):
        coords = route["geometry"]["coordinates"]
        assert 2 <= len(coords) <= 2000
        first_lat, first_lon = parsed["points"][0]
        last_lat, last_lon = parsed["points"][-1]
        assert coords[0] == [round(first_lon, 5), round(first_lat, 5)]
        assert coords[-1] == [round(last_lon, 5), round(last_lat, 5)]


# ---------------------------------------------------------------------------
# Weather and risk per checkpoint
# ---------------------------------------------------------------------------


def test_checkpoint_risk_matches_classify_at_its_eta(result):
    checked = 0
    for route in result["routes"]:
        for cp in route["checkpoints"]:
            series = fake_series_for([snap(cp["lat"], cp["lon"])])
            point = snap(cp["lat"], cp["lon"])
            eta_unix = parse_iso(cp["eta_iso"]).timestamp()
            wind, gust, rain, snow = pick_values(series[point], eta_unix)
            expected = classify(wind, rain, snow, 42000)
            assert cp["risk"] == int(expected.level)
            assert cp["wind_mph"] == expected.wind_mph
            assert cp["rain_in_hr"] == expected.rain_in_hr
            assert cp["snow_in_hr"] == expected.snow_in_hr
            assert cp["limiting"] == expected.limiting
            assert cp["load_rule"] == expected.load_rule
            assert cp["no_data"] is False
            checked += 1
    assert checked > 50


def test_fake_weather_gives_several_levels(result):
    levels = {cp["risk"] for route in result["routes"] for cp in route["checkpoints"]}
    assert len(levels) >= 3


def test_stats_miles_add_up(result):
    for route in result["routes"]:
        stats = route["stats"]
        total = (
            stats["no_travel_miles"] + stats["severe_miles"] + stats["high_miles"]
            + stats["moderate_miles"] + stats["low_miles"] + stats["unknown_miles"]
        )
        assert total == pytest.approx(route["distance_mi"], abs=0.3)
        assert stats["max_risk"] == max(cp["risk"] for cp in route["checkpoints"])


def test_checkpoint_weather_uses_one_call_with_unique_lattice_points():
    series_for = CountingSeriesFor()
    plan.assemble_plan(make_req(), fixture_routes(), series_for, NOW)
    first = series_for.calls[0]
    assert len(first) == len(set(first))
    for lat, lon in first:
        assert abs(lat / 0.25 - round(lat / 0.25)) < 1e-9
        assert abs(lon / 0.25 - round(lon / 0.25)) < 1e-9


def test_no_weather_at_all_gives_no_data_everywhere():
    out = plan.assemble_plan(make_req(), fixture_routes()[:1], lambda points: {}, NOW)
    route = out["routes"][0]
    for cp in route["checkpoints"]:
        assert cp["no_data"] is True
        assert cp["risk"] is None
        assert cp["risk_label"] == "No data"
        assert cp["wind_mph"] is None and cp["gust_mph"] is None
        assert cp["wind_level"] is None and cp["rain_level"] is None and cp["snow_level"] is None
        assert cp["limiting"] == []
    assert route["stats"]["unknown_miles"] == route["distance_mi"]
    assert route["stats"]["avg_risk"] is None
    assert route["stats"]["max_risk"] is None
    assert out["recommendation"]["status"] == "caution"
    assert out["recommendation"]["reason"] == f"Only route available. {route['distance_mi']:.1f} mi without forecast data."
    assert all(value == -1 for row in out["heatmap"]["risk"] for value in row)


# ---------------------------------------------------------------------------
# Heatmap
# ---------------------------------------------------------------------------


def test_heatmap_present_with_the_right_shape(result):
    grid = result["heatmap"]
    assert set(grid) == HEATMAP_KEYS
    assert grid["hours"] == 49
    assert grid["start_iso"] == "2026-12-01T10:00:00Z"  # now floored to the hour
    assert grid["window_start"] == "now"
    assert grid["departure_offset_h"] == 3  # 10:00 -> 13:00
    assert 0 < len(grid["cells"]) <= heatmap.MAX_CELLS
    assert len(grid["risk"]) == 49
    assert all(len(row) == len(grid["cells"]) for row in grid["risk"])


def test_heatmap_only_fetches_cells_not_already_fetched():
    series_for = CountingSeriesFor()
    out = plan.assemble_plan(make_req(), fixture_routes(), series_for, NOW)
    assert len(series_for.calls) == 2
    checkpoint_points = set(series_for.calls[0])
    heatmap_points = series_for.calls[1]
    assert checkpoint_points.isdisjoint(heatmap_points)
    cell_points = {(lat, lon) for lon, lat in out["heatmap"]["cells"]}
    assert set(heatmap_points) == cell_points - checkpoint_points


def test_dallas_denver_heatmap_numbers():
    """The numbers the budget tests below rely on (25-mile checkpoints, 3 routes)."""
    series_for = CountingSeriesFor()
    out = plan.assemble_plan(make_req(), fixture_routes(), series_for, NOW)
    assert len(series_for.calls[0]) == 85  # checkpoint weather points
    assert len(series_for.calls[1]) == 149  # new 0.5-degree cell centers
    assert out["heatmap"]["cell_deg"] == 0.5


def test_heatmap_uses_bigger_cells_when_the_weather_budget_is_short():
    """Like Seattle -> Miami: the checkpoints use most of the minute's budget, and
    the 0.5-degree cells would go over it. 1.0-degree cells (48 new points) fit."""
    series_for = BudgetSeriesFor(limit=85 + 100)
    out = plan.assemble_plan(make_req(), fixture_routes(), series_for, NOW)
    assert [len(call) for call in series_for.calls] == [85, 149, 48]
    assert out["heatmap"]["cell_deg"] == 1.0
    assert out["warnings"] == [DETOUR_WARNING, "Heatmap uses bigger cells, because the weather limit was close."]
    assert all(row.count(-1) == 0 for row in out["heatmap"]["risk"])  # every cell has weather


def test_heatmap_null_with_warning_when_even_2_degree_cells_do_not_fit():
    series_for = BudgetSeriesFor(limit=85 + 10)
    out = plan.assemble_plan(make_req(), fixture_routes(), series_for, NOW)
    assert out["heatmap"] is None
    assert [len(call) for call in series_for.calls] == [85, 149, 48, 23]  # 0.5, 1.0, 2.0 tried
    assert out["warnings"] == [DETOUR_WARNING, "Heatmap skipped because the weather limit was close. Plan again in 21 s."]
    assert len(out["routes"]) == 3  # routes and checkpoints still come back
    assert all(cp["no_data"] is False for route in out["routes"] for cp in route["checkpoints"])


def test_heatmap_null_with_warning_when_weather_service_fails():
    series_for = CountingSeriesFor(fail_on_call=2, error=UpstreamError("down"))
    out = plan.assemble_plan(make_req(), fixture_routes(), series_for, NOW)
    assert out["heatmap"] is None
    assert out["warnings"] == [DETOUR_WARNING, "Heatmap skipped because the weather service did not answer."]
    assert len(series_for.calls) == 2  # a service error is not retried with bigger cells


def test_checkpoint_weather_errors_go_up():
    with pytest.raises(RateLimited):
        plan.assemble_plan(make_req(), fixture_routes(), CountingSeriesFor(1, RateLimited("busy", 30)), NOW)
    with pytest.raises(UpstreamError):
        plan.assemble_plan(make_req(), fixture_routes(), CountingSeriesFor(1, UpstreamError("down")), NOW)


def test_heatmap_starts_at_the_departure_when_it_is_more_than_48_hours_away():
    req = make_req(departure_utc=NOW + timedelta(days=4))  # 2026-12-05T10:20:30Z
    out = plan.assemble_plan(req, fixture_routes()[:1], fake_series_for, NOW)
    grid = out["heatmap"]
    assert grid["window_start"] == "departure"
    assert grid["start_iso"] == "2026-12-05T10:00:00Z"  # the departure, floored to the hour
    assert grid["departure_offset_h"] == 0
    assert all(value != -1 for row in grid["risk"] for value in row)  # the forecast covers it


def test_heatmap_starts_now_when_the_departure_is_within_48_hours():
    req = make_req(departure_utc=NOW + timedelta(hours=47))
    out = plan.assemble_plan(req, fixture_routes()[:1], fake_series_for, NOW)
    assert out["heatmap"]["window_start"] == "now"
    assert out["heatmap"]["departure_offset_h"] == 47  # 10:00 -> 47 h 20 min later


# ---------------------------------------------------------------------------
# Too many weather points
# ---------------------------------------------------------------------------


def long_route(lat):
    """A straight 4,800 km east-west route along one latitude, with progress at both ends."""
    points = [(lat, -120.0 + 0.5 * i) for i in range(101)]  # -120 to -70
    length_m = sum(haversine_m(points[i - 1], points[i]) for i in range(1, len(points)))
    return {
        "points": points,
        "progress": [
            {"pointIndex": 0, "travelTimeInSeconds": 0},
            {"pointIndex": 100, "travelTimeInSeconds": 180000},
        ],
        "length_m": length_m,
        "travel_time_s": 180000,
        "departure_iso": "2026-12-01T13:00:00Z",
        "arrival_iso": "2026-12-03T15:00:00Z",
        "source": "tomtom",
        "via": None,
    }


def test_long_trip_at_10_miles_uses_a_coarser_weather_grid():
    """About 2 x 200 points on the 0.25 grid (more than 300), but 2 x 100 on the 0.5 grid."""
    routes = [long_route(30.0), long_route(31.0)]
    series_for = CountingSeriesFor()
    out = plan.assemble_plan(make_req(interval_miles=10), routes, series_for, NOW)
    checkpoint_points = series_for.calls[0]
    assert len(checkpoint_points) <= plan.MAX_LATTICE_POINTS
    for lat, lon in checkpoint_points:
        assert snap(lat, lon, 0.5) == (lat, lon)  # every point is on the 0.5 grid
    assert (
        "Long trip: weather points are 0.5 degrees apart (about 56 km) instead of 0.25, "
        "to stay inside the free weather limit."
    ) in out["warnings"]
    # Checkpoints still sit every 10 miles, each with its own ETA.
    miles = [cp["mile"] for cp in out["routes"][0]["checkpoints"]]
    assert miles[1] == 10.0 and miles[2] == 20.0
    assert all(cp["no_data"] is False for cp in out["routes"][0]["checkpoints"])


def test_weather_grid_choice():
    routes = [long_route(30.0), long_route(31.0)]
    cps = [
        plan.sample_checkpoints(r["points"], r["progress"], r["length_m"], r["travel_time_s"], DEPARTURE, 10)
        for r in routes
    ]
    grid_deg, lattice = plan.choose_weather_grid(cps, 10)
    assert grid_deg == 0.5
    assert len(lattice) <= 300
    cps_50 = [
        plan.sample_checkpoints(r["points"], r["progress"], r["length_m"], r["travel_time_s"], DEPARTURE, 50)
        for r in routes
    ]
    assert plan.choose_weather_grid(cps_50, 50)[0] == 0.25


def test_more_than_300_points_even_on_the_1_degree_grid_raises_validation_error(monkeypatch):
    monkeypatch.setattr(plan, "MAX_LATTICE_POINTS", 5)
    routes = [long_route(30.0), long_route(31.0)]
    series_for = CountingSeriesFor()
    with pytest.raises(PlanValidationError) as info:
        plan.assemble_plan(make_req(interval_miles=10), routes, series_for, NOW)
    assert info.value.field == "interval_miles"
    assert info.value.message == (
        "This trip is too long for 10-mile checkpoints on the free weather tier. Choose 25 or 50 miles."
    )
    assert series_for.calls == []  # no weather is fetched


@pytest.mark.parametrize(
    "interval, expected",
    [
        (10, "This trip is too long for 10-mile checkpoints on the free weather tier. Choose 25 or 50 miles."),
        (25, "This trip is too long for 25-mile checkpoints on the free weather tier. Choose 50 miles."),
        (50, "This trip is too long for the free weather tier. Choose a shorter trip."),
    ],
)
def test_too_many_points_message_only_suggests_larger_intervals(interval, expected):
    assert plan.too_many_points_message(interval) == expected


def test_long_trip_at_50_miles_is_allowed():
    routes = [long_route(30.0), long_route(31.0)]
    out = plan.assemble_plan(make_req(interval_miles=50), routes, fake_series_for, NOW)
    assert len(out["routes"]) == 2


# ---------------------------------------------------------------------------
# Warnings from the via-waypoint fallback
# ---------------------------------------------------------------------------


def test_detour_warning_names_the_detour_route():
    routes = fixture_routes()
    routes[2] = {**routes[2], "source": "via_waypoint", "via": {"lat": 35.9, "lon": -100.2}}
    out = plan.assemble_plan(make_req(), routes, fake_series_for, NOW)
    assert out["warnings"][0] == "TomTom returned 2 routes; Route C is a detour via a waypoint."
    assert out["routes"][2]["source"] == "via_waypoint"
    assert out["routes"][2]["via"] == {"lat": 35.9, "lon": -100.2}


def test_two_detours_and_fewer_than_three_routes():
    routes = fixture_routes()
    routes[1] = {**routes[1], "source": "via_waypoint", "via": {"lat": 36.0, "lon": -99.0}}
    routes[2] = {**routes[2], "source": "via_waypoint", "via": {"lat": 35.0, "lon": -101.0}}
    out = plan.assemble_plan(make_req(), routes, fake_series_for, NOW)
    assert out["warnings"][0] == "TomTom returned 1 route; Routes B and C are detours via waypoints."

    out = plan.assemble_plan(make_req(), fixture_routes("tomtom_dallas_denver.json"), fake_series_for, NOW)
    assert out["warnings"] == ["Only 2 distinct truck routes were found."]


def test_route_warnings():
    def labelled(*sources):
        return [{"label": plan.route_label(i), "source": source} for i, source in enumerate(sources)]

    assert plan.route_warnings(labelled("tomtom", "tomtom", "tomtom")) == []
    assert plan.route_warnings(labelled("tomtom", "tomtom", "via_waypoint")) == [
        "TomTom returned 2 routes; Route C is a detour via a waypoint."
    ]
    assert plan.route_warnings(labelled("tomtom", "via_waypoint")) == [
        "TomTom returned 1 route; Route B is a detour via a waypoint.",
        "Only 2 distinct truck routes were found.",
    ]
    assert plan.route_warnings(labelled("tomtom")) == ["Only 1 distinct truck route was found."]


def test_vehicle_weight_kg():
    assert plan.vehicle_weight_kg(38000, 15000) == 32237  # 15,000 kg + 38,000 lb in kg
    assert plan.vehicle_weight_kg(1, 15000) == 15000
