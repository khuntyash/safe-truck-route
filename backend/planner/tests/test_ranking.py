"""Tests for ranking, recommendation status and reason text (docs/risk-logic.md section 13)."""

import pytest

from planner.services.risk import (
    rank_key,
    rank_routes,
    recommendation_reason,
    recommendation_status,
)

LABELS_BY_NAME = {"A": "Route A", "B": "Route B", "C": "Route C"}
IDS_BY_NAME = {"A": 0, "B": 1, "C": 2}


def make_route(
    name: str,
    no_travel: float = 0.0,
    severe: float = 0.0,
    high: float = 0.0,
    avg: float | None = 0.0,
    duration_s: int = 46800,
    unknown: float = 0.0,
) -> dict:
    """A route dict with the default values from docs/risk-logic.md section 13."""
    return {
        "id": IDS_BY_NAME[name],
        "label": LABELS_BY_NAME[name],
        "distance_mi": 800.0,
        "duration_s": duration_s,
        "stats": {
            "no_travel_miles": no_travel,
            "severe_miles": severe,
            "high_miles": high,
            "moderate_miles": 0.0,
            "low_miles": 0.0,
            "unknown_miles": unknown,
            "avg_risk": avg,
            "max_risk": None,
        },
    }


def rank_and_explain(routes: list[dict]) -> tuple[list[str], str, str]:
    """Rank the routes, then return (order of labels, reason, status)."""
    ranked = rank_routes(routes)
    best = ranked[0]
    runner_up = ranked[1] if len(ranked) > 1 else None
    order = [r["label"][-1] for r in ranked]
    reason = recommendation_reason(best, runner_up)
    status = recommendation_status(best["stats"])
    return order, reason, status


def test_r1_average_risk_breaks_the_tie():
    routes = [
        make_route("A", severe=0.0, high=30.0, avg=0.80, duration_s=50400),
        make_route("B", severe=10.0, high=0.0, avg=0.50, duration_s=46800),
        make_route("C", severe=0.0, high=30.0, avg=0.70, duration_s=54000),
    ]
    order, reason, status = rank_and_explain(routes)
    assert order == ["C", "A", "B"]
    assert reason == "Same Severe and High miles; lowest average risk (0.7 vs 0.8)."
    assert status == "caution"


def test_r2_no_travel_goes_last_and_time_breaks_the_tie():
    routes = [
        make_route("A", no_travel=5.0, severe=0.0, high=0.0, avg=0.40, duration_s=46800),
        make_route("B", no_travel=0.0, severe=40.0, high=0.0, avg=1.50, duration_s=54000),
        make_route("C", no_travel=0.0, severe=40.0, high=0.0, avg=1.50, duration_s=50400),
    ]
    order, reason, status = rank_and_explain(routes)
    assert order == ["C", "B", "A"]
    assert reason == "Same Severe and High miles and the same average risk (1.5); fastest (14 h 0 min vs 15 h 0 min)."
    assert status == "caution"


def test_r3_every_route_has_no_travel():
    routes = [
        make_route("A", no_travel=12.5, severe=0.0, high=0.0, avg=1.0, duration_s=40000),
        make_route("B", no_travel=5.0, severe=10.0, high=0.0, avg=1.2, duration_s=41000),
        make_route("C", no_travel=5.0, severe=0.0, high=0.0, avg=1.1, duration_s=42000),
    ]
    order, reason, status = rank_and_explain(routes)
    assert order == ["C", "B", "A"]
    assert reason == "Fewest Severe miles (0.0 vs 10.0)."
    assert status == "no_safe_route"


def test_r4_rounding_of_the_average_lets_time_decide():
    routes = [
        make_route("A", avg=0.704, duration_s=40000),
        make_route("B", avg=0.701, duration_s=42000),
    ]
    order, reason, status = rank_and_explain(routes)
    assert order == ["A", "B"]
    assert reason == "Same Severe and High miles and the same average risk (0.7); fastest (11 h 7 min vs 11 h 40 min)."
    assert status == "ok"


def test_r5_missing_data_does_not_change_order_but_sets_caution():
    routes = [
        make_route("A", avg=0.10, unknown=240.0, duration_s=46800),
        make_route("B", avg=0.90, unknown=0.0, duration_s=46800),
    ]
    order, reason, status = rank_and_explain(routes)
    assert order == ["A", "B"]
    assert reason == (
        "Same Severe and High miles; lowest average risk (0.1 vs 0.9). "
        "240.0 mi without forecast data."
    )
    assert status == "caution"


# ---------------------------------------------------------------------------
# The other reason texts and edge cases.
# ---------------------------------------------------------------------------


def test_only_one_route():
    order, reason, status = rank_and_explain([make_route("A", avg=0.2)])
    assert order == ["A"]
    assert reason == "Only route available."
    assert status == "ok"


def test_only_one_route_with_unknown_miles_gets_the_note():
    order, reason, status = rank_and_explain([make_route("A", avg=0.2, unknown=12.5)])
    assert reason == "Only route available. 12.5 mi without forecast data."
    assert status == "caution"


def test_two_identical_routes_pick_route_a():
    routes = [make_route("B", avg=0.5), make_route("A", avg=0.5)]
    order, reason, status = rank_and_explain(routes)
    assert order == ["A", "B"]  # id is the final tie-break
    assert reason == "Routes are equal on every criterion; picked Route A."
    assert status == "ok"


def test_avg_risk_none_loses_on_step_3():
    routes = [
        make_route("A", avg=None, unknown=800.0, duration_s=40000),
        make_route("B", avg=3.5, duration_s=50000),
    ]
    order, reason, status = rank_and_explain(routes)
    assert order == ["B", "A"]
    assert reason == "Same Severe and High miles; lowest average risk (3.5 vs no data)."
    assert status == "ok"


def test_route_without_no_travel_beats_route_with_less_severe():
    # 50 No Travel miles must not beat 5 Severe miles.
    routes = [
        make_route("A", no_travel=50.0, severe=0.0, avg=0.5),
        make_route("B", no_travel=0.0, severe=5.0, avg=0.5),
    ]
    order, reason, status = rank_and_explain(routes)
    assert order == ["B", "A"]
    assert reason == "Only route(s) without No Travel segments."
    assert status == "caution"


def test_fewest_no_travel_miles_reason():
    routes = [
        make_route("A", no_travel=12.5, avg=1.0),
        make_route("B", no_travel=5.0, severe=30.0, avg=2.0),
    ]
    order, reason, status = rank_and_explain(routes)
    assert order == ["B", "A"]
    assert reason == "Fewest No Travel miles (5.0 vs 12.5)."
    assert status == "no_safe_route"


def test_fewest_high_miles_reason():
    routes = [
        make_route("A", severe=12.0, high=40.0, avg=0.3),
        make_route("B", severe=12.0, high=12.5, avg=0.9),
    ]
    order, reason, status = rank_and_explain(routes)
    assert order == ["B", "A"]
    assert reason == "Same Severe miles; fewest High miles (12.5 vs 40.0)."
    assert status == "caution"


def test_moderate_only_route_is_ok():
    route = make_route("A", avg=1.0)
    route["stats"]["moderate_miles"] = 800.0
    assert recommendation_status(route["stats"]) == "ok"


def test_miles_compared_at_one_decimal():
    # 10.04 and 10.01 both show as 10.0, so Severe is a tie and High decides.
    routes = [
        make_route("A", severe=10.01, high=5.0, avg=1.0),
        make_route("B", severe=10.04, high=1.0, avg=1.0),
    ]
    order, reason, _ = rank_and_explain(routes)
    assert order == ["B", "A"]
    assert reason == "Same Severe miles; fewest High miles (1.0 vs 5.0)."


def test_rank_key_shape():
    key = rank_key(make_route("C", no_travel=0.0, severe=1.25, high=2.0, avg=None))
    assert key == (False, 0.0, 1.3, 2.0, 9.0, 46800, 2)


def test_rank_routes_sets_rank_and_recommended_and_keeps_input_order():
    routes = [
        make_route("A", severe=20.0),
        make_route("B", severe=10.0),
        make_route("C", severe=0.0),
    ]
    ranked = rank_routes(routes)
    assert [r["label"] for r in routes] == ["Route A", "Route B", "Route C"]  # input order kept
    assert [r["label"] for r in ranked] == ["Route C", "Route B", "Route A"]
    assert [r["rank"] for r in ranked] == [1, 2, 3]
    assert [r["recommended"] for r in ranked] == [True, False, False]


@pytest.mark.parametrize(
    "stats_change, expected",
    [
        ({}, "ok"),
        ({"high_miles": 0.1}, "caution"),
        ({"severe_miles": 0.1}, "caution"),
        ({"unknown_miles": 0.1}, "caution"),
        ({"no_travel_miles": 0.1, "unknown_miles": 3.0}, "no_safe_route"),
    ],
)
def test_recommendation_status(stats_change, expected):
    stats = make_route("A")["stats"]
    stats.update(stats_change)
    assert recommendation_status(stats) == expected


def test_small_average_difference_lets_travel_time_decide():
    """Real Dallas-Denver case: averages 0.06 and 0.09 are the same at 1 decimal, so the faster route wins."""
    slow_detour = make_route("A", avg=0.06, duration_s=49740)
    fast = make_route("B", avg=0.09, duration_s=42600)
    ranked = rank_routes([slow_detour, fast])
    assert [route["label"] for route in ranked] == ["Route B", "Route A"]
    assert recommendation_reason(ranked[0], ranked[1]) == (
        "Same Severe and High miles and the same average risk (0.1); fastest (11 h 50 min vs 13 h 49 min)."
    )


def test_time_reason_does_not_say_same_risk_when_moderate_miles_differ():
    """Real Cheyenne-SLC case: 10 Moderate miles vs 0, both averages 0.0. The text only claims what is equal."""
    fast = make_route("A", avg=0.0, duration_s=23340)
    fast["stats"]["moderate_miles"] = 10.0
    slow = make_route("B", avg=0.0, duration_s=33060)
    ranked = rank_routes([fast, slow])
    reason = recommendation_reason(ranked[0], ranked[1])
    assert reason == "Same Severe and High miles and the same average risk (0.0); fastest (6 h 29 min vs 9 h 11 min)."
    assert "Same risk" not in reason


def test_time_reason_when_both_times_print_the_same():
    """Less than a minute apart: we do not print "6 h 28 min vs 6 h 28 min"."""
    ranked = rank_routes([make_route("A", duration_s=23290), make_route("B", duration_s=23300)])
    assert recommendation_reason(ranked[0], ranked[1]) == (
        "Same Severe and High miles and the same average risk (0.0); about the same travel time (6 h 28 min); "
        "picked Route A."
    )
