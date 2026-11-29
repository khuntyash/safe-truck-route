"""Tests for the corridor heatmap (docs/risk-logic.md section 10)."""

import json
from pathlib import Path

from planner.services import heatmap, tomtom
from planner.services.risk import classify
from planner.services.hour_pick import pick_values

FIXTURES = Path(__file__).parent / "fixtures"
START = 1_796_083_200  # 2026-12-01T00:00:00Z, a whole hour
HOUR = 3600


def straight_line(start, end, n=200):
    """n points evenly spaced in lat/lon from start to end ((lat, lon) tuples)."""
    points = []
    for i in range(n):
        f = i / (n - 1)
        points.append((start[0] + (end[0] - start[0]) * f, start[1] + (end[1] - start[1]) * f))
    return points


def fixture_route_points(with_detour=False):
    """The 2 real Dallas-Denver TomTom routes, plus the real midpoint detour if asked."""
    data = json.loads((FIXTURES / "tomtom_dallas_denver.json").read_text(encoding="utf-8"))
    points = [route["points"] for route in tomtom.parse_response(data)]
    if with_detour:
        detour = json.loads((FIXTURES / "tomtom_dallas_denver_detour.json").read_text(encoding="utf-8"))
        points.append(tomtom.parse_response(detour)[0]["points"])
    return points


def constant_series(wind=10.0, gust=15.0, rain=0.0, showers=0.0, snow=0.0, hours=72, start=START):
    """A series with the same values every hour."""
    return {
        "times": [start + h * HOUR for h in range(hours)],
        "wind": [wind] * hours,
        "gust": [gust] * hours,
        "rain": [rain] * hours,
        "showers": [showers] * hours,
        "snow": [snow] * hours,
    }


def is_multiple(value, step):
    return abs(value / step - round(value / step)) < 1e-9


# ---------------------------------------------------------------------------
# build_corridor_cells
# ---------------------------------------------------------------------------


def test_fixture_routes_give_at_most_max_cells():
    cells, cell_deg, warnings = heatmap.build_corridor_cells(fixture_route_points())
    assert 0 < len(cells) <= heatmap.MAX_CELLS
    assert cell_deg == 0.5
    assert warnings == []


def test_dallas_denver_with_three_routes_keeps_half_degree_cells():
    """Decision 3 in the README: MAX_CELLS is 220 (our first plan said 150), because
    Dallas-Denver with its 3 routes needs more than 150 cells at 0.5 degree."""
    cells, cell_deg, warnings = heatmap.build_corridor_cells(fixture_route_points(with_detour=True))
    assert cell_deg == 0.5
    assert 150 < len(cells) <= heatmap.MAX_CELLS
    assert warnings == []


def test_min_cell_deg_skips_the_smaller_sizes():
    cells, cell_deg, warnings = heatmap.build_corridor_cells(fixture_route_points(), min_cell_deg=1.0)
    assert cell_deg == 1.0
    assert warnings == []
    for lon, lat in cells:
        assert is_multiple(lon, 1.0) and is_multiple(lat, 1.0)
    cells, cell_deg, warnings = heatmap.build_corridor_cells(fixture_route_points(), min_cell_deg=2.0)
    assert cell_deg == 2.0
    assert warnings == ["Heatmap is coarse (2-degree cells) on this long trip."]


def test_short_route_uses_half_degree_cells():
    # Dallas to about 200 km west: few cells, so 0.5 degree is kept.
    cells, cell_deg, warnings = heatmap.build_corridor_cells([straight_line((32.78, -96.80), (32.78, -98.95))])
    assert cell_deg == 0.5
    assert len(cells) <= heatmap.MAX_CELLS
    assert warnings == []
    for lon, lat in cells:
        assert is_multiple(lon, 0.5) and is_multiple(lat, 0.5)


def test_long_route_switches_to_one_degree_cells():
    # About 3,600 km east-west: more than MAX_CELLS (220) cells at 0.5, but not at 1.0.
    route = straight_line((35.1, -120.0), (35.1, -80.0), n=400)
    points = heatmap.corridor_points([route])
    assert len(heatmap._cells_for(points, 0.5)) > heatmap.MAX_CELLS

    cells, cell_deg, warnings = heatmap.build_corridor_cells([route])
    assert cell_deg == 1.0
    assert len(cells) <= heatmap.MAX_CELLS
    assert warnings == []
    for lon, lat in cells:
        assert is_multiple(lon, 1.0) and is_multiple(lat, 1.0)


def test_very_long_trip_uses_two_degree_cells_and_warns():
    routes = [
        straight_line((30.1, -120.0), (30.1, -75.0), n=400),
        straight_line((35.1, -120.0), (35.1, -75.0), n=400),
        straight_line((40.1, -120.0), (40.1, -75.0), n=400),
    ]
    assert len(heatmap._cells_for(heatmap.corridor_points(routes), 1.0)) > heatmap.MAX_CELLS
    cells, cell_deg, warnings = heatmap.build_corridor_cells(routes)
    assert cell_deg == 2.0
    assert len(cells) <= heatmap.MAX_CELLS
    assert warnings == ["Heatmap is coarse (2-degree cells) on this long trip."]
    for lon, lat in cells:
        assert is_multiple(lon, 2.0) and is_multiple(lat, 2.0)


def test_cell_centers_are_quarter_degree_lattice_points():
    cells, _, _ = heatmap.build_corridor_cells(fixture_route_points())
    for lon, lat in cells:
        assert is_multiple(lat, 0.25)
        assert is_multiple(lon, 0.25)


def test_cells_are_unique_sorted_by_lat_then_lon_and_stable():
    routes = fixture_route_points()
    cells, _, _ = heatmap.build_corridor_cells(routes)
    assert len(cells) == len(set(cells))
    assert cells == sorted(cells, key=lambda cell: (cell[1], cell[0]))
    # The same input gives the same output, and the route order does not matter.
    assert heatmap.build_corridor_cells(routes)[0] == cells
    assert heatmap.build_corridor_cells(list(reversed(routes)))[0] == cells


def test_corridor_is_about_100_km_wide():
    # A north-south route along lon -100: the corridor reaches about 50 km
    # (0.59 degree of lon at lat 40) on each side, so cells at -100.5 and -99.5 exist.
    route = straight_line((39.0, -100.0), (41.0, -100.0))
    points = heatmap.corridor_points([route])
    lons = [lon for _, lon in points]
    assert min(lons) < -100.55
    assert max(lons) > -99.45
    cells, cell_deg, _ = heatmap.build_corridor_cells([route])
    assert cell_deg == 0.5
    cell_lons = {lon for lon, _ in cells}
    assert {-100.5, -100.0, -99.5}.issubset(cell_lons)


def test_cells_are_lon_lat_and_weather_point_is_lat_lon():
    assert heatmap.cell_weather_point((-97.5, 33.0)) == (33.0, -97.5)


def test_empty_input_gives_no_cells():
    assert heatmap.build_corridor_cells([]) == ([], 0.5, [])


# ---------------------------------------------------------------------------
# build_grid
# ---------------------------------------------------------------------------


def test_grid_shape_is_49_hours_by_n_cells():
    cells = [(-97.5, 33.0), (-97.0, 33.0), (-97.5, 33.5)]
    series = {heatmap.cell_weather_point(cell): constant_series() for cell in cells}
    grid = heatmap.build_grid(cells, 0.5, series, START, 20000, START + 3 * HOUR)

    assert grid["hours"] == 49
    assert grid["cell_deg"] == 0.5
    assert grid["start_iso"] == "2026-12-01T00:00:00Z"
    assert grid["cells"] == [[-97.5, 33.0], [-97.0, 33.0], [-97.5, 33.5]]
    for name in ("risk", "wind", "rain", "snow"):
        assert len(grid[name]) == 49
        for row in grid[name]:
            assert len(row) == len(cells)


def test_known_cell_matches_classify_at_that_hour():
    # Weather that changes every hour, so a wrong hour pick would show.
    cell = (-104.0, 39.5)
    hours = 72
    series = {
        "times": [START + h * HOUR for h in range(hours)],
        "wind": [20.0 + h for h in range(hours)],
        "gust": [30.0 + h for h in range(hours)],
        "rain": [0.01 * h for h in range(hours)],
        "showers": [0.005 * h for h in range(hours)],
        "snow": [0.1 * (h % 40) for h in range(hours)],
    }
    grid = heatmap.build_grid([cell], 0.5, {(39.5, -104.0): series}, START, 42000, START)

    for h in (0, 7, 18, 30, 48):
        wind, _gust, rain, snow = pick_values(series, START + h * HOUR)
        expected = classify(wind, rain, snow, 42000)
        assert grid["risk"][h][0] == int(expected.level)
        assert grid["wind"][h][0] == expected.wind_mph
        assert grid["rain"][h][0] == expected.rain_in_hr
        assert grid["snow"][h][0] == expected.snow_in_hr
    # Hour 18 uses the values labelled hour 18: wind 38, rain 0.18 + 0.09 = 0.27.
    assert grid["wind"][18][0] == 38.0
    assert grid["rain"][18][0] == 0.27


def test_grid_uses_the_user_load():
    cell = (-100.0, 35.0)
    series = {(35.0, -100.0): constant_series(wind=40.0)}
    light = heatmap.build_grid([cell], 0.5, series, START, 20000, START)
    heavy = heatmap.build_grid([cell], 0.5, series, START, 45000, START)
    assert light["risk"][0][0] == 2  # High
    assert heavy["risk"][0][0] == 3  # Severe by rule L3


def test_missing_series_or_null_value_gives_minus_one():
    cells = [(-100.0, 35.0), (-99.5, 35.0)]
    series = constant_series()
    series["snow"][5] = None
    grid = heatmap.build_grid(cells, 0.5, {(35.0, -100.0): series}, START, 20000, START)

    assert grid["risk"][5][0] == -1
    assert grid["wind"][5][0] is None and grid["rain"][5][0] is None and grid["snow"][5][0] is None
    assert grid["risk"][4][0] == 0
    # The second cell has no series at all.
    assert all(row[1] == -1 for row in grid["risk"])
    assert all(row[1] is None for row in grid["wind"])


def test_hours_past_the_series_end_are_no_data():
    cell = (-100.0, 35.0)
    series = {(35.0, -100.0): constant_series(hours=10)}
    grid = heatmap.build_grid([cell], 0.5, series, START, 20000, START)
    assert grid["risk"][9][0] == 0
    assert grid["risk"][10][0] == -1
    assert grid["risk"][48][0] == -1


def test_values_are_rounded_like_checkpoints():
    cell = (-100.0, 35.0)
    series = {(35.0, -100.0): constant_series(wind=24.95, rain=0.2, showers=0.045, snow=0.494)}
    grid = heatmap.build_grid([cell], 0.5, series, START, 20000, START)
    assert grid["wind"][0][0] == 25.0
    assert grid["rain"][0][0] == 0.25
    assert grid["snow"][0][0] == 0.49
    assert grid["risk"][0][0] == 2  # rain 0.25 is High


# ---------------------------------------------------------------------------
# departure_offset_h
# ---------------------------------------------------------------------------


def test_departure_offset_whole_hours_rounded_down():
    assert heatmap.departure_offset_h(START, START) == 0
    assert heatmap.departure_offset_h(START, START + 30 * 60) == 0
    assert heatmap.departure_offset_h(START, START + 29 * HOUR) == 29
    assert heatmap.departure_offset_h(START, START + 29 * HOUR + 59 * 60) == 29
    assert heatmap.departure_offset_h(START, START + 48 * HOUR) == 48


def test_window_starts_now_when_the_departure_is_within_48_hours():
    now = START + 20 * 60  # 00:20
    assert heatmap.window_start(now, now) == (START, "now")
    assert heatmap.window_start(now, START + 48 * HOUR + 59 * 60) == (START, "now")


def test_window_starts_at_the_departure_hour_when_it_is_more_than_48_hours_away():
    now = START + 20 * 60
    departure = START + 6 * 24 * HOUR + 9 * HOUR + 30 * 60  # 6 days later, 09:30
    assert heatmap.window_start(now, departure) == (START + 6 * 24 * HOUR + 9 * HOUR, "departure")
    assert heatmap.window_start(now, START + 49 * HOUR) == (START + 49 * HOUR, "departure")


def test_departure_offset_is_none_outside_0_to_48():
    assert heatmap.departure_offset_h(START, START + 49 * HOUR) is None
    assert heatmap.departure_offset_h(START, START + 5 * 24 * HOUR) is None
    assert heatmap.departure_offset_h(START, START - 60) is None


def test_grid_departure_offset_null_when_more_than_48_hours():
    cell = (-100.0, 35.0)
    series = {(35.0, -100.0): constant_series()}
    grid = heatmap.build_grid([cell], 0.5, series, START, 20000, START + 60 * HOUR)
    assert grid["departure_offset_h"] is None
    grid = heatmap.build_grid([cell], 0.5, series, START, 20000, START + 5 * HOUR)
    assert grid["departure_offset_h"] == 5
