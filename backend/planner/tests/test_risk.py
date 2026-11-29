"""Tests for checkpoint risk, segment miles, route stats and format_duration.

The tables are the ones in docs/risk-logic.md sections 11 and 12.
"""

import pytest

from planner.services.risk import (
    LABELS,
    RULE_L1_TEXT,
    RULE_L2_TEXT,
    RULE_L3_TEXT,
    UNKNOWN_LABEL,
    Level,
    apply_load_rules,
    classify,
    format_duration,
    level_label,
    rain_level,
    round_half_up,
    route_stats,
    segment_miles,
    snow_level,
    wind_level,
)

# ---------------------------------------------------------------------------
# docs/risk-logic.md section 11: every row of the checkpoint table.
# Columns: row, wind, rain, snow, load_lb, expected level (None = no data).
# ---------------------------------------------------------------------------
SECTION_11_ROWS = [
    (1, 0.0, 0.00, 0.00, 20000, 0),
    (2, 24.9, 0.00, 0.00, 20000, 0),
    (3, 25.0, 0.00, 0.00, 20000, 1),
    (4, 34.9, 0.00, 0.00, 20000, 1),
    (5, 35.0, 0.00, 0.00, 20000, 2),
    (6, 35.0, 0.00, 0.00, 40000, 2),
    (7, 35.0, 0.00, 0.00, 40001, 3),
    (8, 44.9, 0.00, 0.00, 45000, 3),
    (9, 38.0, 0.00, 0.00, 35000, 2),
    (10, 45.0, 0.00, 0.00, 30000, 3),
    (11, 45.0, 0.00, 0.00, 30001, 4),
    (12, 54.9, 0.00, 0.00, 10000, 3),
    (13, 55.0, 0.00, 0.00, 1, 4),
    (14, 10.0, 0.09, 0.00, 20000, 0),
    (15, 10.0, 0.10, 0.00, 20000, 1),
    (16, 10.0, 0.25, 0.00, 20000, 2),
    (17, 10.0, 0.50, 0.00, 20000, 3),
    (18, 10.0, 1.00, 0.00, 20000, 3),
    (19, 10.0, 1.01, 0.00, 20000, 4),
    (20, 10.0, 0.00, 0.49, 20000, 0),
    (21, 10.0, 0.00, 0.50, 20000, 1),
    (22, 10.0, 0.00, 1.00, 20000, 2),
    (23, 10.0, 0.00, 2.00, 20000, 3),
    (24, 10.0, 0.00, 3.00, 20000, 3),
    (25, 10.0, 0.00, 3.01, 20000, 4),
    (26, 30.0, 0.32, 0.00, 20000, 2),
    (27, 40.0, 0.00, 3.50, 45000, 4),
    (28, 40.0, 0.00, 0.00, 45000, 3),
    (29, 20.0, 0.30, 1.50, 20000, 2),
    (30, 10.0, None, 0.00, 20000, None),
    (31, 34.96, 0.00, 0.00, 20000, 2),
    (32, 10.0, 0.08 + 0.03, 0.00, 20000, 1),  # rain + showers
    (33, 24.95, 0.00, 0.00, 20000, 1),
    (34, 10.0, 0.245, 0.00, 20000, 2),
]


@pytest.mark.parametrize(
    "row, wind, rain, snow, load_lb, expected",
    SECTION_11_ROWS,
    ids=[f"row{r[0]}" for r in SECTION_11_ROWS],
)
def test_section_11_level(row, wind, rain, snow, load_lb, expected):
    result = classify(wind, rain, snow, load_lb)
    assert result.level == expected
    if expected is None:
        assert result.no_data is True
    else:
        assert result.no_data is False
        assert isinstance(result.level, Level)


# Rows where the spec also names the limiting factor.
@pytest.mark.parametrize(
    "wind, rain, snow, load_lb, expected_limiting",
    [
        (30.0, 0.32, 0.00, 20000, ["rain"]),  # row 26
        (40.0, 0.00, 3.50, 45000, ["snow"]),  # row 27
        (20.0, 0.30, 1.50, 20000, ["snow", "rain"]),  # row 29
    ],
    ids=["row26", "row27", "row29"],
)
def test_section_11_limiting(wind, rain, snow, load_lb, expected_limiting):
    assert classify(wind, rain, snow, load_lb).limiting == expected_limiting


def test_row_27_wind_is_severe_by_l3_but_snow_wins():
    result = classify(40.0, 0.00, 3.50, 45000)
    assert result.wind_level == Level.SEVERE
    assert result.snow_level == Level.NO_TRAVEL
    assert result.level == Level.NO_TRAVEL
    assert result.load_rule == RULE_L3_TEXT


def test_row_28_load_rule_is_set():
    result = classify(40.0, 0.00, 0.00, 45000)
    assert result.level == Level.SEVERE
    assert result.wind_level == Level.SEVERE
    assert result.load_rule == RULE_L3_TEXT
    assert result.limiting == ["wind"]


def test_row_30_no_data():
    result = classify(10.0, None, 0.00, 20000)
    assert result.no_data is True
    assert result.level is None
    assert result.wind_level is None
    assert result.rain_level is None
    assert result.snow_level is None
    assert result.limiting == []
    assert result.load_rule is None


# Rows 31-34: the value shown is the rounded value that was classified.
@pytest.mark.parametrize(
    "wind, rain, snow, field, shown, level",
    [
        (34.96, 0.00, 0.00, "wind_mph", 35.0, Level.HIGH),  # row 31
        (10.0, 0.08 + 0.03, 0.00, "rain_in_hr", 0.11, Level.MODERATE),  # row 32
        (24.95, 0.00, 0.00, "wind_mph", 25.0, Level.MODERATE),  # row 33
        (10.0, 0.245, 0.00, "rain_in_hr", 0.25, Level.HIGH),  # row 34
    ],
    ids=["row31", "row32", "row33", "row34"],
)
def test_section_11_rounded_value_is_shown(wind, rain, snow, field, shown, level):
    result = classify(wind, rain, snow, 20000)
    assert getattr(result, field) == shown
    assert result.level == level


# Load rule text, rows 6-13 (only rows that trigger a rule have text).
@pytest.mark.parametrize(
    "wind, load_lb, expected_rule",
    [
        (35.0, 40000, None),  # row 6
        (35.0, 40001, RULE_L3_TEXT),  # row 7
        (44.9, 45000, RULE_L3_TEXT),  # row 8
        (38.0, 35000, None),  # row 9
        (45.0, 30000, None),  # row 10
        (45.0, 30001, RULE_L2_TEXT),  # row 11
        (54.9, 10000, None),  # row 12
        (55.0, 1, RULE_L1_TEXT),  # row 13
    ],
)
def test_section_11_load_rule_text(wind, load_lb, expected_rule):
    assert classify(wind, 0.0, 0.0, load_lb).load_rule == expected_rule


# ---------------------------------------------------------------------------
# Extra boundary tests a strict reviewer may try.
# ---------------------------------------------------------------------------


def test_round_half_up_is_not_python_round():
    assert round(24.95, 1) == 24.9  # the problem we avoid
    assert round_half_up(24.95, 1) == 25.0
    assert round_half_up(0.245, 2) == 0.25
    assert round_half_up(2.675, 2) == 2.68
    assert round_half_up(0.1 + 0.2, 2) == 0.3
    assert round_half_up(34.94, 1) == 34.9


def test_wind_54_95_rounds_to_55_and_is_no_travel():
    result = classify(54.95, 0.0, 0.0, 1000)
    assert result.wind_mph == 55.0
    assert result.level == Level.NO_TRAVEL
    assert result.load_rule == RULE_L1_TEXT


def test_wind_54_94_stays_severe_with_light_load():
    result = classify(54.94, 0.0, 0.0, 1000)
    assert result.wind_mph == 54.9
    assert result.level == Level.SEVERE
    assert result.load_rule is None


def test_rain_1_004_rounds_to_1_00_and_stays_severe():
    result = classify(0.0, 1.004, 0.0, 1000)
    assert result.rain_in_hr == 1.0
    assert result.level == Level.SEVERE


def test_rain_1_005_rounds_to_1_01_and_is_no_travel():
    result = classify(0.0, 1.005, 0.0, 1000)
    assert result.rain_in_hr == 1.01
    assert result.level == Level.NO_TRAVEL


def test_snow_rounds_to_two_decimals():
    result = classify(0.0, 0.0, 0.495, 1000)
    assert result.snow_in_hr == 0.5
    assert result.level == Level.MODERATE


def test_load_exactly_30000_at_50_mph_is_severe():
    result = classify(50.0, 0.0, 0.0, 30000)
    assert result.level == Level.SEVERE
    assert result.load_rule is None


def test_load_30001_at_50_mph_is_no_travel():
    result = classify(50.0, 0.0, 0.0, 30001)
    assert result.level == Level.NO_TRAVEL
    assert result.load_rule == RULE_L2_TEXT


def test_heavy_load_with_low_wind_changes_nothing():
    result = classify(34.9, 0.0, 0.0, 80000)
    assert result.level == Level.MODERATE
    assert result.load_rule is None


def test_heavy_load_at_wind_45_is_no_travel_not_severe():
    # 45 mph is in the L2 range, not the L3 range.
    result = classify(45.0, 0.0, 0.0, 45000)
    assert result.level == Level.NO_TRAVEL
    assert result.load_rule == RULE_L2_TEXT


def test_load_rules_never_lower_a_level():
    # Even if the base level passed in is higher, the rule keeps it.
    level, rule = apply_load_rules(40.0, Level.NO_TRAVEL, 45000)
    assert level == Level.NO_TRAVEL
    assert rule == RULE_L3_TEXT
    # Without a rule, the base level is returned unchanged.
    level, rule = apply_load_rules(10.0, Level.HIGH, 80000)
    assert level == Level.HIGH
    assert rule is None


def test_load_rules_never_change_rain_or_snow_level():
    result = classify(40.0, 0.30, 1.50, 45000)
    assert result.wind_level == Level.SEVERE
    assert result.rain_level == Level.HIGH
    assert result.snow_level == Level.HIGH
    assert result.level == Level.SEVERE
    assert result.limiting == ["wind"]


def test_limiting_lists_all_three_in_order_on_a_tie():
    result = classify(36.0, 0.30, 1.20, 20000)
    assert result.level == Level.HIGH
    assert result.limiting == ["wind", "snow", "rain"]


def test_limiting_is_empty_when_low():
    result = classify(5.0, 0.01, 0.0, 20000)
    assert result.level == Level.LOW
    assert result.limiting == []


@pytest.mark.parametrize(
    "wind, rain, snow",
    [(None, 0.0, 0.0), (10.0, None, 0.0), (10.0, 0.0, None), (None, None, None)],
)
def test_any_missing_value_gives_no_data(wind, rain, snow):
    result = classify(wind, rain, snow, 20000)
    assert result.no_data is True
    assert result.level is None


def test_no_data_even_when_other_values_are_dangerous():
    # We never classify with only part of the data.
    result = classify(60.0, None, 0.0, 20000)
    assert result.level is None
    assert result.no_data is True


@pytest.mark.parametrize(
    "mph, expected",
    [(24.99, Level.LOW), (25.0, Level.MODERATE), (44.99, Level.HIGH), (45.0, Level.SEVERE),
     (55.0, Level.NO_TRAVEL), (120.0, Level.NO_TRAVEL)],
)
def test_wind_level_table(mph, expected):
    assert wind_level(mph) == expected


@pytest.mark.parametrize(
    "in_hr, expected",
    [(0.0, Level.LOW), (0.249, Level.MODERATE), (0.499, Level.HIGH), (1.0, Level.SEVERE),
     (1.0001, Level.NO_TRAVEL)],
)
def test_rain_level_table(in_hr, expected):
    assert rain_level(in_hr) == expected


@pytest.mark.parametrize(
    "in_hr, expected",
    [(0.0, Level.LOW), (0.999, Level.MODERATE), (1.999, Level.HIGH), (3.0, Level.SEVERE),
     (3.0001, Level.NO_TRAVEL)],
)
def test_snow_level_table(in_hr, expected):
    assert snow_level(in_hr) == expected


def test_levels_and_labels():
    assert [int(level) for level in Level] == [0, 1, 2, 3, 4]
    assert LABELS[Level.NO_TRAVEL] == "No Travel"
    assert [LABELS[level] for level in Level] == ["Low", "Moderate", "High", "Severe", "No Travel"]
    assert UNKNOWN_LABEL == "No data"
    assert level_label(None) == "No data"
    assert level_label(3) == "Severe"


# ---------------------------------------------------------------------------
# docs/risk-logic.md section 12: segment miles and route stats.
# ---------------------------------------------------------------------------


def test_s1_segments_and_stats():
    seg = segment_miles([0.0, 10.0, 20.0, 25.0])
    assert seg == pytest.approx([5.0, 10.0, 7.5, 2.5])
    assert sum(seg) == pytest.approx(25.0)

    stats = route_stats([0, 2, 3, 0], seg)
    assert stats["high_miles"] == 10.0
    assert stats["severe_miles"] == 7.5
    assert stats["low_miles"] == 7.5
    assert stats["moderate_miles"] == 0.0
    assert stats["no_travel_miles"] == 0.0
    assert stats["unknown_miles"] == 0.0
    assert stats["avg_risk"] == 1.7
    assert stats["max_risk"] == 3


def test_s2_short_route_two_checkpoints():
    seg = segment_miles([0.0, 8.0])
    assert seg == pytest.approx([4.0, 4.0])


def test_s3_exact_multiple_has_no_duplicate_end():
    seg = segment_miles([0.0, 10.0, 20.0, 30.0])
    assert seg == pytest.approx([5.0, 10.0, 10.0, 5.0])
    assert sum(seg) == pytest.approx(30.0)


def test_s4_last_target_dropped_near_end():
    seg = segment_miles([0.0, 10.0, 20.0, 30.05])
    assert seg == pytest.approx([5.0, 10.0, 10.025, 5.025])
    assert sum(seg) == pytest.approx(30.05)


def test_s5_no_travel_and_unknown():
    seg = segment_miles([0.0, 10.0, 20.0])
    assert seg == pytest.approx([5.0, 10.0, 5.0])

    stats = route_stats([0, 4, None], seg)
    assert stats["no_travel_miles"] == 10.0
    assert stats["unknown_miles"] == 5.0
    assert stats["severe_miles"] == 0.0  # No Travel is not counted as Severe
    assert stats["low_miles"] == 5.0
    assert stats["avg_risk"] == 2.7  # 2.666... rounded to 1 decimal
    assert stats["max_risk"] == 4


def test_segment_miles_always_sum_to_route_distance():
    miles = [0.0, 10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 69.09]
    assert sum(segment_miles(miles)) == pytest.approx(69.09)


def test_segment_miles_edge_cases():
    assert segment_miles([]) == []
    assert segment_miles([0.0]) == [0.0]


def test_route_stats_all_unknown():
    stats = route_stats([None, None], [4.0, 4.0])
    assert stats["unknown_miles"] == 8.0
    assert stats["avg_risk"] is None
    assert stats["max_risk"] is None


def test_route_stats_rounds_miles_half_up():
    # 0.05 + 0.1 = 0.15000000000000002 as a float; it must show as 0.2.
    stats = route_stats([2, 2], [0.05, 0.1])
    assert stats["high_miles"] == 0.2


def test_route_stats_accepts_level_enum_values():
    stats = route_stats([Level.HIGH, Level.LOW], [5.0, 5.0])
    assert stats["high_miles"] == 5.0
    assert stats["avg_risk"] == 1.0
    assert stats["max_risk"] == 2
    assert type(stats["max_risk"]) is int


def test_route_stats_length_mismatch_raises():
    with pytest.raises(ValueError):
        route_stats([0, 1], [1.0])


# ---------------------------------------------------------------------------
# F1-F3: format_duration.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "seconds, expected",
    [
        (40000, "11 h 7 min"),  # F1
        (50400, "14 h 0 min"),  # F2
        (90, "0 h 2 min"),  # F3
        (89, "0 h 1 min"),
        (0, "0 h 0 min"),
        (3599, "1 h 0 min"),
    ],
)
def test_format_duration(seconds, expected):
    assert format_duration(seconds) == expected
