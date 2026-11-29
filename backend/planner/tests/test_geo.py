import pytest

from planner.services.geo import (
    METERS_PER_MILE,
    bearing_deg,
    cumulative_m,
    haversine_m,
    interpolate_along,
    offset_point,
    simplify,
    snap,
)

DALLAS = (32.7767, -96.7970)
DENVER = (39.7392, -104.9903)
ONE_DEGREE_AT_EQUATOR_M = 111195.08  # 6371008.8 * pi / 180


def test_haversine_dallas_to_denver_is_about_1065_km():
    assert haversine_m(DALLAS, DENVER) == pytest.approx(1_065_000, rel=0.01)


def test_haversine_one_degree_on_equator():
    assert haversine_m((0.0, 0.0), (0.0, 1.0)) == pytest.approx(ONE_DEGREE_AT_EQUATOR_M, rel=1e-6)
    assert haversine_m(DALLAS, DALLAS) == 0.0


@pytest.mark.parametrize(
    "b, expected",
    [((1.0, 0.0), 0.0), ((0.0, 1.0), 90.0), ((-1.0, 0.0), 180.0), ((0.0, -1.0), 270.0)],
)
def test_bearing_main_directions(b, expected):
    assert bearing_deg((0.0, 0.0), b) == pytest.approx(expected, abs=1e-9)


def test_bearing_is_in_range():
    value = bearing_deg(DENVER, DALLAS)
    assert 0.0 <= value < 360.0
    assert 90.0 < value < 180.0  # Dallas is south-east of Denver


@pytest.mark.parametrize("bearing", [0.0, 45.0, 90.0, 135.0, 225.0, 300.0])
def test_offset_point_distance_and_bearing(bearing):
    moved = offset_point(DALLAS, bearing, 50_000)
    assert haversine_m(DALLAS, moved) == pytest.approx(50_000, rel=1e-6)
    diff = (bearing_deg(DALLAS, moved) - bearing + 180.0) % 360.0 - 180.0  # 359.999... counts as 0
    assert diff == pytest.approx(0.0, abs=1e-6)


def test_perpendicular_offset_of_a_route():
    route_bearing = bearing_deg(DALLAS, DENVER)
    left = offset_point(DALLAS, (route_bearing - 90) % 360, 25_000)
    right = offset_point(DALLAS, (route_bearing + 90) % 360, 25_000)
    assert haversine_m(left, right) == pytest.approx(50_000, rel=1e-4)


def test_offset_zero_distance_returns_same_point():
    moved = offset_point(DALLAS, 123.0, 0.0)
    assert moved == pytest.approx(DALLAS)


def test_cumulative_m():
    points = [(0.0, 0.0), (0.0, 1.0), (0.0, 2.0)]
    cum = cumulative_m(points)
    assert cum[0] == 0.0
    assert cum == pytest.approx([0.0, ONE_DEGREE_AT_EQUATOR_M, 2 * ONE_DEGREE_AT_EQUATOR_M], rel=1e-6)
    assert cumulative_m([]) == []
    assert cumulative_m([DALLAS]) == [0.0]


def test_interpolate_along_start_middle_and_past_end():
    points = [(0.0, 0.0), (0.0, 1.0), (0.0, 2.0)]
    cum = cumulative_m(points)
    assert interpolate_along(points, cum, 0.0) == (0.0, 0.0)
    middle = interpolate_along(points, cum, cum[-1] / 2)
    assert middle == pytest.approx((0.0, 1.0))
    quarter = interpolate_along(points, cum, cum[-1] / 4)
    assert quarter == pytest.approx((0.0, 0.5))
    assert interpolate_along(points, cum, cum[-1] + 5_000) == (0.0, 2.0)
    assert interpolate_along(points, cum, -10.0) == (0.0, 0.0)


def test_interpolate_along_skips_zero_length_segment():
    points = [(0.0, 0.0), (0.0, 1.0), (0.0, 1.0), (0.0, 2.0)]
    cum = cumulative_m(points)
    assert interpolate_along(points, cum, cum[1]) == pytest.approx((0.0, 1.0))
    assert interpolate_along(points, cum, cum[1] * 1.5) == pytest.approx((0.0, 1.5))


def _line(n: int, step_deg: float) -> list[tuple[float, float]]:
    return [(0.0, i * step_deg) for i in range(n)]


def test_simplify_keeps_both_ends_and_drops_close_points():
    points = _line(101, 0.001)  # about 111 m between points
    result = simplify(points, min_step_m=500)
    assert result[0] == points[0]
    assert result[-1] == points[-1]
    assert len(result) < len(points)
    for a, b in zip(result[:-2], result[1:-1]):
        assert haversine_m(a, b) >= 500


def test_simplify_respects_max_points():
    points = _line(5000, 0.01)  # about 1.1 km between points, so step 1 keeps them all
    result = simplify(points, min_step_m=500, max_points=2000)
    assert len(result) == 2000
    assert result[0] == points[0]
    assert result[-1] == points[-1]
    assert len(set(result)) == len(result)


def test_simplify_short_lines_unchanged():
    assert simplify([]) == []
    assert simplify([DALLAS]) == [DALLAS]
    assert simplify([DALLAS, DENVER]) == [DALLAS, DENVER]


def test_simplify_rejects_bad_max_points():
    with pytest.raises(ValueError):
        simplify(_line(10, 0.1), max_points=1)


def test_snap_example_from_spec():
    assert snap(32.88, -96.62) == (33.0, -96.5)


@pytest.mark.parametrize(
    "lat, lon, expected",
    [
        (-33.87, -151.21, (-33.75, -151.25)),
        (-0.1, -0.1, (0.0, 0.0)),
        (-0.2, -0.2, (-0.25, -0.25)),
        (-32.625, -96.875, (-32.5, -96.75)),  # exactly halfway goes up (toward +infinity)
        (32.75, -96.75, (32.75, -96.75)),  # already on the grid
    ],
)
def test_snap_negative_numbers_and_halfway(lat, lon, expected):
    assert snap(lat, lon) == expected


def test_snap_other_grid_size_and_no_float_noise():
    assert snap(32.88, -96.62, deg=0.5) == (33.0, -96.5)
    assert snap(32.74, -96.24, deg=1.0) == (33.0, -96.0)
    lat, lon = snap(0.3 * 3, 0.1 * 7)  # 0.8999999999999999 and 0.7000000000000001
    assert (lat, lon) == (1.0, 0.75)


def test_meters_per_mile():
    assert METERS_PER_MILE == 1609.344
