import logging
from datetime import datetime, timedelta, timezone

import pytest

from planner.services.checkpoints import rest_seconds, sample_checkpoints
from planner.services.geo import METERS_PER_MILE, cumulative_m

DEPARTURE = datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc)

# P1 line: (0, 0) to (0, 1) with 11 evenly spaced points.
P1_POINTS = [(0.0, i / 10) for i in range(11)]
P1_CUM = cumulative_m(P1_POINTS)
P1_LENGTH_M = P1_CUM[-1]  # about 111,195 m
P1_MILES = [0, 10, 20, 30, 40, 50, 60, 69.09]


def seconds_after_departure(checkpoint: dict) -> float:
    return (checkpoint["eta"] - DEPARTURE).total_seconds()


def miles(checkpoints: list[dict]) -> list[float]:
    return [c["mile"] for c in checkpoints]


def p1_progress_anchors_only() -> list[dict]:
    return [
        {"pointIndex": 0, "travelTimeInSeconds": 0},
        {"pointIndex": 10, "travelTimeInSeconds": 3600},
    ]


def p1b_progress_every_point() -> list[dict]:
    return [
        {"pointIndex": i, "travelTimeInSeconds": 360 * i, "distanceInMeters": P1_CUM[i]}
        for i in range(11)
    ]


def check_p1_result(result: list[dict]) -> None:
    assert P1_LENGTH_M == pytest.approx(111_195, rel=1e-4)
    assert miles(result) == pytest.approx(P1_MILES, rel=1e-3, abs=1e-9)
    assert [c["idx"] for c in result] == list(range(8))
    assert result[1]["lon"] == pytest.approx(0.14473, rel=1e-3)
    assert result[1]["lat"] == pytest.approx(0.0, abs=1e-12)
    assert seconds_after_departure(result[1]) == pytest.approx(3600 * 10 / 69.09, rel=1e-3)
    assert result[-1]["eta"] == DEPARTURE + timedelta(seconds=3600)
    assert result[-1]["lon"] == pytest.approx(1.0)


def test_p1_haversine_path():
    result = sample_checkpoints(P1_POINTS, p1_progress_anchors_only(), P1_LENGTH_M, 3600, DEPARTURE, 10)
    check_p1_result(result)


def test_p1b_tomtom_distance_path():
    result = sample_checkpoints(P1_POINTS, p1b_progress_every_point(), P1_LENGTH_M, 3600, DEPARTURE, 10)
    check_p1_result(result)


def test_p1b_uses_tomtom_distances_not_haversine():
    # TomTom says the line is twice as long as haversine. The TomTom path must trust it.
    progress = [
        {"pointIndex": i, "travelTimeInSeconds": 360 * i, "distanceInMeters": 2 * P1_CUM[i]}
        for i in range(11)
    ]
    # length_m is the haversine length on purpose: only the TomTom path gives 2 x 69.09 miles.
    result = sample_checkpoints(P1_POINTS, progress, P1_LENGTH_M, 3600, DEPARTURE, 10)
    assert result[-1]["mile"] == pytest.approx(2 * 69.09, rel=1e-3)
    assert result[1]["lon"] == pytest.approx(0.14473 / 2, rel=1e-3)


def test_haversine_path_scales_to_tomtom_length():
    # Only 2 progress entries, so haversine is used, then scaled to the summary length.
    length_m = 2 * P1_LENGTH_M
    result = sample_checkpoints(P1_POINTS, p1_progress_anchors_only(), length_m, 3600, DEPARTURE, 10)
    assert result[-1]["mile"] == pytest.approx(length_m / METERS_PER_MILE)
    assert result[1]["lon"] == pytest.approx(0.14473 / 2, rel=1e-3)


def test_p2_interval_50():
    result = sample_checkpoints(P1_POINTS, p1_progress_anchors_only(), P1_LENGTH_M, 3600, DEPARTURE, 50)
    assert miles(result) == pytest.approx([0, 50, 69.09], rel=1e-3, abs=1e-9)
    assert result[-1]["eta"] == DEPARTURE + timedelta(seconds=3600)


def straight_route(total_miles: float, n_points: int = 31) -> tuple[list, float]:
    """A straight line along the equator of the given length, plus its length in meters."""
    length_m = total_miles * METERS_PER_MILE
    one_degree_m = cumulative_m([(0.0, 0.0), (0.0, 1.0)])[-1]
    end_lon = length_m / one_degree_m
    points = [(0.0, end_lon * i / (n_points - 1)) for i in range(n_points)]
    return points, length_m


def test_drop_rule_route_30_05_miles():
    points, length_m = straight_route(30.05)
    progress = [{"pointIndex": 0, "travelTimeInSeconds": 0}, {"pointIndex": 30, "travelTimeInSeconds": 1800}]
    result = sample_checkpoints(points, progress, length_m, 1800, DEPARTURE, 10)
    assert miles(result) == pytest.approx([0, 10, 20, 30.05])


def test_route_exactly_30_miles_has_no_duplicate():
    points, length_m = straight_route(30.0)
    progress = [{"pointIndex": 0, "travelTimeInSeconds": 0}, {"pointIndex": 30, "travelTimeInSeconds": 1800}]
    result = sample_checkpoints(points, progress, length_m, 1800, DEPARTURE, 10)
    assert miles(result) == pytest.approx([0, 10, 20, 30])


def test_route_shorter_than_interval():
    points, length_m = straight_route(8.0)
    result = sample_checkpoints(points, [], length_m, 600, DEPARTURE, 10)
    assert miles(result) == pytest.approx([0, 8])


def test_tiny_route_keeps_mile_zero():
    points, length_m = straight_route(0.05)
    result = sample_checkpoints(points, [], length_m, 30, DEPARTURE, 10)
    assert miles(result) == pytest.approx([0, 0.05])


def test_gap_of_more_than_0_1_mile_is_kept():
    points, length_m = straight_route(30.2)
    result = sample_checkpoints(points, [], length_m, 1800, DEPARTURE, 10)
    assert miles(result) == pytest.approx([0, 10, 20, 30, 30.2])


def test_empty_progress_logs_warning_and_uses_linear_time(caplog):
    with caplog.at_level(logging.WARNING, logger="planner.services.checkpoints"):
        result = sample_checkpoints(P1_POINTS, [], P1_LENGTH_M, 3600, DEPARTURE, 10)
    assert any(record.levelno == logging.WARNING for record in caplog.records)
    total_miles = P1_LENGTH_M / METERS_PER_MILE
    for c in result:
        assert seconds_after_departure(c) == pytest.approx(3600 * c["mile"] / total_miles, abs=1e-3)


def test_progress_with_data_does_not_warn(caplog):
    with caplog.at_level(logging.WARNING, logger="planner.services.checkpoints"):
        sample_checkpoints(P1_POINTS, p1_progress_anchors_only(), P1_LENGTH_M, 3600, DEPARTURE, 10)
    assert caplog.records == []


def test_eta_follows_uneven_progress():
    # The first half of the line takes 3000 s and the second half only 600 s.
    progress = [
        {"pointIndex": 0, "travelTimeInSeconds": 0},
        {"pointIndex": 5, "travelTimeInSeconds": 3000},
        {"pointIndex": 10, "travelTimeInSeconds": 3600},
    ]
    result = sample_checkpoints(P1_POINTS, progress, P1_LENGTH_M, 3600, DEPARTURE, 10)
    half_miles = P1_CUM[5] / METERS_PER_MILE
    # Mile 10 is in the first half: 3000 * 10 / half_miles seconds.
    assert seconds_after_departure(result[1]) == pytest.approx(3000 * 10 / half_miles, rel=1e-6)
    # Mile 40 is in the second half.
    expected_40 = 3000 + 600 * (40 - half_miles) / half_miles
    assert seconds_after_departure(result[4]) == pytest.approx(expected_40, rel=1e-6)


def test_etas_strictly_increase_when_time_increases():
    result = sample_checkpoints(P1_POINTS, p1b_progress_every_point(), P1_LENGTH_M, 3600, DEPARTURE, 10)
    etas = [c["eta"] for c in result]
    for earlier, later in zip(etas, etas[1:]):
        assert later > earlier
    miles_list = miles(result)
    for earlier, later in zip(miles_list, miles_list[1:]):
        assert later > earlier


def test_first_and_last_checkpoint():
    result = sample_checkpoints(P1_POINTS, p1b_progress_every_point(), P1_LENGTH_M, 3600, DEPARTURE, 25)
    first, last = result[0], result[-1]
    assert first["mile"] == 0.0
    assert first["eta"] == DEPARTURE
    assert (first["lat"], first["lon"]) == P1_POINTS[0]
    assert last["mile"] == pytest.approx(P1_LENGTH_M / METERS_PER_MILE)
    assert last["eta"] == DEPARTURE + timedelta(seconds=3600)
    assert (last["lat"], last["lon"]) == pytest.approx(P1_POINTS[-1])
    for c in result:
        assert c["eta"].tzinfo is not None
        assert c["eta"].utcoffset() == timedelta(0)


def test_progress_times_that_go_backwards_are_ignored():
    progress = [
        {"pointIndex": 0, "travelTimeInSeconds": 0},
        {"pointIndex": 3, "travelTimeInSeconds": 2000},
        {"pointIndex": 6, "travelTimeInSeconds": 1000},  # bad: earlier than the anchor before it
        {"pointIndex": 10, "travelTimeInSeconds": 3600},
    ]
    result = sample_checkpoints(P1_POINTS, progress, P1_LENGTH_M, 3600, DEPARTURE, 10)
    etas = [c["eta"] for c in result]
    for earlier, later in zip(etas, etas[1:]):
        assert later >= earlier
    assert etas[-1] == DEPARTURE + timedelta(seconds=3600)


def test_summary_time_wins_over_last_progress_entry():
    progress = [
        {"pointIndex": 0, "travelTimeInSeconds": 0},
        {"pointIndex": 10, "travelTimeInSeconds": 3590},
    ]
    result = sample_checkpoints(P1_POINTS, progress, P1_LENGTH_M, 3600, DEPARTURE, 10)
    assert result[-1]["eta"] == DEPARTURE + timedelta(seconds=3600)


def test_zero_length_segment_in_polyline():
    points = [(0.0, 0.0), (0.0, 0.5), (0.0, 0.5), (0.0, 1.0)]
    result = sample_checkpoints(points, [], P1_LENGTH_M, 3600, DEPARTURE, 10)
    assert miles(result) == pytest.approx(P1_MILES, rel=1e-3, abs=1e-9)
    assert result[1]["lon"] == pytest.approx(0.14473, rel=1e-3)
    assert result[-1]["lon"] == pytest.approx(1.0)


def test_departure_in_other_timezone_is_returned_in_utc():
    other = DEPARTURE.astimezone(timezone(timedelta(hours=-6)))
    result = sample_checkpoints(P1_POINTS, p1_progress_anchors_only(), P1_LENGTH_M, 3600, other, 10)
    assert result[0]["eta"] == DEPARTURE
    assert result[0]["eta"].utcoffset() == timedelta(0)


def test_one_point_polyline():
    result = sample_checkpoints([(32.7, -96.8)], [], 0.0, 0, DEPARTURE, 10)
    assert result == [{"idx": 0, "mile": 0.0, "lat": 32.7, "lon": -96.8, "eta": DEPARTURE}]


def test_zero_length_route():
    points = [(32.7, -96.8), (32.7, -96.8)]
    result = sample_checkpoints(points, p1_progress_anchors_only()[:1], 0.0, 0, DEPARTURE, 10)
    assert result == [{"idx": 0, "mile": 0.0, "lat": 32.7, "lon": -96.8, "eta": DEPARTURE}]


@pytest.mark.parametrize(
    "points, departure, interval",
    [
        ([], DEPARTURE, 10),
        (P1_POINTS, datetime(2026, 12, 1, 14, 0), 10),  # naive datetime
        (P1_POINTS, DEPARTURE, 0),
    ],
)
def test_bad_input_raises_value_error(points, departure, interval):
    with pytest.raises(ValueError):
        sample_checkpoints(points, [], P1_LENGTH_M, 3600, departure, interval)


# ---------------------------------------------------------------------------
# Rest breaks (one driver: 30 min after 8 h of driving, 10 h off after 11 h)
# ---------------------------------------------------------------------------

HOUR_S = 3600


@pytest.mark.parametrize(
    "driving_h, rest_h",
    [
        (0, 0),
        (7.5, 0),
        (8, 0),  # exactly 8 h: no break needed yet
        (8.25, 0.5),  # past 8 h: the 30-minute break
        (11, 0.5),  # exactly 11 h: arrived, no 10-hour rest needed
        (11 + 50 / 60, 10.5),  # Dallas-Denver: 30 min break + 10 h off
        (19, 10.5),  # 8 h into the second shift: no second break yet
        (19.5, 11),  # second 30-minute break
        (22.5, 21),  # 2 full shifts (2 x 10.5 h) + 0.5 h
        (47 + 12 / 60, 42),  # Seattle-Miami: 4 full shifts (4 x 10.5 h), then 3 h 12 min more
    ],
)
def test_rest_seconds(driving_h, rest_h):
    assert rest_seconds(driving_h * HOUR_S) == pytest.approx(rest_h * HOUR_S)


def test_etas_include_rest_breaks():
    """A 200-mile straight route driven in 20 h: checkpoints after 11 h of driving are 10.5 h later."""
    points, length_m = straight_route(200.0)
    progress = [{"pointIndex": 0, "travelTimeInSeconds": 0}, {"pointIndex": len(points) - 1, "travelTimeInSeconds": 20 * HOUR_S}]
    result = sample_checkpoints(points, progress, length_m, 20 * HOUR_S, DEPARTURE, 50)
    # Miles 0, 50, 100, 150, 200 are reached after 0, 5, 10, 15 and 20 h of driving.
    expected_h = [0, 5, 10.5, 15 + 10.5, 20 + 11]
    assert [seconds_after_departure(cp) / HOUR_S for cp in result] == pytest.approx(expected_h)
