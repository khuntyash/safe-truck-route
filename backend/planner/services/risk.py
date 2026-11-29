"""Risk rules: checkpoint risk, route stats, ranking and the recommendation text.

The rules are explained in docs/risk-logic.md (section numbers below point there).
This module is pure Python: no Django and no network, so it is easy to test.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from enum import IntEnum


class Level(IntEnum):
    """Risk levels. IntEnum lets us use max() and >= on them directly."""

    LOW = 0
    MODERATE = 1
    HIGH = 2
    SEVERE = 3
    NO_TRAVEL = 4


LABELS: dict[Level, str] = {
    Level.LOW: "Low",
    Level.MODERATE: "Moderate",
    Level.HIGH: "High",
    Level.SEVERE: "Severe",
    Level.NO_TRAVEL: "No Travel",
}
UNKNOWN_LABEL = "No data"

# --- Thresholds (docs/risk-logic.md section 3). Lower bound included, upper bound excluded,
# --- except the top of Severe for rain and snow, which is included.
WIND_MODERATE_MPH = 25.0
WIND_HIGH_MPH = 35.0
WIND_SEVERE_MPH = 45.0
WIND_NO_TRAVEL_MPH = 55.0

RAIN_MODERATE_IN_HR = 0.10
RAIN_HIGH_IN_HR = 0.25
RAIN_SEVERE_IN_HR = 0.50
RAIN_SEVERE_MAX_IN_HR = 1.00  # 1.00 is still Severe; above it is No Travel

SNOW_MODERATE_IN_HR = 0.5
SNOW_HIGH_IN_HR = 1.0
SNOW_SEVERE_IN_HR = 2.0
SNOW_SEVERE_MAX_IN_HR = 3.0  # 3.0 is still Severe; above it is No Travel

# --- Load rules (section 6). "Over" means strictly greater.
LOAD_L2_OVER_LB = 30_000
LOAD_L3_OVER_LB = 40_000

RULE_L1_TEXT = "Wind 55+ mph: No Travel for any load"
RULE_L2_TEXT = "Wind 45-54 mph with load over 30,000 lb: No Travel"
RULE_L3_TEXT = "Wind 35-44 mph with load over 40,000 lb: Severe"

# --- Rounding (section 4).
WIND_DECIMALS = 1
PRECIP_DECIMALS = 2  # rain and snow
MILES_DECIMALS = 1
# Average risk is shown and compared with 1 decimal (our first plan used 2). On an 800-mile
# trip with 25-mile checkpoints, one checkpoint moving up one level changes the
# average by about 0.03. So a 2-decimal difference is just where checkpoints
# happened to land, and it let a 2-hour-slower detour win over a route with the
# same Severe and High miles. With 1 decimal, the brief's step 4 (shortest
# travel time) decides when the risk is really the same.
AVG_DECIMALS = 1

# avg_risk is None when every checkpoint has no data. The ranking treats it as 9,
# which is worse than any real average (the real maximum is 4), so it loses step 3.
UNKNOWN_AVG_RANK_VALUE = 9

SECONDS_PER_MINUTE = 60
MINUTES_PER_HOUR = 60

# Names of the variables, in the order used for the "limiting" list.
LIMITING_ORDER = ("wind", "snow", "rain")


def round_half_up(x: float, places: int) -> float:
    """Round like a person does: 24.95 -> 25.0 (Python's round() gives 24.9).

    Decimal(str(x)) uses the number as it is written, not the binary float.
    """
    step = Decimal(1).scaleb(-places)  # 0.1 or 0.01
    return float(Decimal(str(x)).quantize(step, rounding=ROUND_HALF_UP))


# ---------------------------------------------------------------------------
# Level for one variable (section 3)
# ---------------------------------------------------------------------------


def wind_level(mph: float) -> Level:
    """Level for sustained wind speed in mph."""
    if mph < WIND_MODERATE_MPH:
        return Level.LOW
    if mph < WIND_HIGH_MPH:
        return Level.MODERATE
    if mph < WIND_SEVERE_MPH:
        return Level.HIGH
    if mph < WIND_NO_TRAVEL_MPH:
        return Level.SEVERE
    return Level.NO_TRAVEL


def rain_level(in_hr: float) -> Level:
    """Level for rain in inches per hour. Exactly 1.00 is still Severe."""
    if in_hr < RAIN_MODERATE_IN_HR:
        return Level.LOW
    if in_hr < RAIN_HIGH_IN_HR:
        return Level.MODERATE
    if in_hr < RAIN_SEVERE_IN_HR:
        return Level.HIGH
    if in_hr <= RAIN_SEVERE_MAX_IN_HR:
        return Level.SEVERE
    return Level.NO_TRAVEL


def snow_level(in_hr: float) -> Level:
    """Level for snowfall in inches per hour. Exactly 3.0 is still Severe."""
    if in_hr < SNOW_MODERATE_IN_HR:
        return Level.LOW
    if in_hr < SNOW_HIGH_IN_HR:
        return Level.MODERATE
    if in_hr < SNOW_SEVERE_IN_HR:
        return Level.HIGH
    if in_hr <= SNOW_SEVERE_MAX_IN_HR:
        return Level.SEVERE
    return Level.NO_TRAVEL


def apply_load_rules(wind_mph: float, base: Level, load_lb: int) -> tuple[Level, str | None]:
    """Apply the brief's load rules to the wind level (section 6).

    Returns (new wind level, rule text or None). The rules only raise the level,
    never lower it.
    """
    if wind_mph >= WIND_NO_TRAVEL_MPH:
        return Level.NO_TRAVEL, RULE_L1_TEXT
    if WIND_SEVERE_MPH <= wind_mph < WIND_NO_TRAVEL_MPH and load_lb > LOAD_L2_OVER_LB:
        return max(base, Level.NO_TRAVEL), RULE_L2_TEXT
    if WIND_HIGH_MPH <= wind_mph < WIND_SEVERE_MPH and load_lb > LOAD_L3_OVER_LB:
        return max(base, Level.SEVERE), RULE_L3_TEXT
    return base, None


# ---------------------------------------------------------------------------
# Checkpoint risk (sections 4, 5 and 7)
# ---------------------------------------------------------------------------


@dataclass
class CheckpointRisk:
    """The risk result for one checkpoint (or one heatmap cell at one hour)."""

    level: Level | None  # None means no data
    wind_level: Level | None  # after the load rules
    rain_level: Level | None
    snow_level: Level | None
    limiting: list[str] = field(default_factory=list)  # e.g. ["snow", "rain"]
    load_rule: str | None = None
    no_data: bool = False
    # The rounded values that were classified (the UI shows these same numbers).
    wind_mph: float | None = None
    rain_in_hr: float | None = None
    snow_in_hr: float | None = None


def classify(
    wind_mph: float | None,
    rain_in_hr: float | None,
    snow_in_hr: float | None,
    load_lb: int,
) -> CheckpointRisk:
    """Turn the weather values and the load into one risk level.

    Steps: round (wind 1 decimal, rain and snow 2 decimals), find the level of
    each variable, apply the load rules to wind, then take the worst level.
    If any value is missing, the result is "no data" (never Low).
    """
    if wind_mph is None or rain_in_hr is None or snow_in_hr is None:
        return CheckpointRisk(
            level=None,
            wind_level=None,
            rain_level=None,
            snow_level=None,
            limiting=[],
            load_rule=None,
            no_data=True,
            wind_mph=None if wind_mph is None else round_half_up(wind_mph, WIND_DECIMALS),
            rain_in_hr=None if rain_in_hr is None else round_half_up(rain_in_hr, PRECIP_DECIMALS),
            snow_in_hr=None if snow_in_hr is None else round_half_up(snow_in_hr, PRECIP_DECIMALS),
        )

    wind = round_half_up(wind_mph, WIND_DECIMALS)
    rain = round_half_up(rain_in_hr, PRECIP_DECIMALS)
    snow = round_half_up(snow_in_hr, PRECIP_DECIMALS)

    wind_after_load, load_rule = apply_load_rules(wind, wind_level(wind), load_lb)
    rain_lvl = rain_level(rain)
    snow_lvl = snow_level(snow)

    level = max(wind_after_load, rain_lvl, snow_lvl)

    # The limiting variables are the ones that reach the final level.
    levels_by_name = {"wind": wind_after_load, "snow": snow_lvl, "rain": rain_lvl}
    limiting: list[str] = []
    if level > Level.LOW:
        for name in LIMITING_ORDER:
            if levels_by_name[name] == level:
                limiting.append(name)

    return CheckpointRisk(
        level=level,
        wind_level=wind_after_load,
        rain_level=rain_lvl,
        snow_level=snow_lvl,
        limiting=limiting,
        load_rule=load_rule,
        no_data=False,
        wind_mph=wind,
        rain_in_hr=rain,
        snow_in_hr=snow,
    )


def level_label(level: Level | int | None) -> str:
    """Text for a level, e.g. "Severe". None gives "No data"."""
    if level is None:
        return UNKNOWN_LABEL
    return LABELS[Level(level)]


# ---------------------------------------------------------------------------
# Segment miles and route stats (section 8)
# ---------------------------------------------------------------------------


def segment_miles(miles: list[float]) -> list[float]:
    """Miles of road each checkpoint stands for (the midpoint rule).

    Each checkpoint covers half the gap back to the previous checkpoint and half
    the gap forward to the next one. The first and last checkpoints get only one
    half gap. If miles starts at 0 and ends at the route distance, the result
    adds up to the route distance.
    """
    n = len(miles)
    result: list[float] = []
    for i in range(n):
        next_mile = miles[min(i + 1, n - 1)]
        prev_mile = miles[max(i - 1, 0)]
        result.append((next_mile - prev_mile) / 2)
    return result


def route_stats(levels: list[int | None], seg_miles: list[float]) -> dict:
    """Sum the segment miles per level, and find the average and max risk.

    levels[i] is the risk of checkpoint i (None = no data), seg_miles[i] its miles.
    Mile values and avg_risk are rounded half up to 1 decimal.
    avg_risk is weighted by distance and uses known checkpoints only.
    """
    if len(levels) != len(seg_miles):
        raise ValueError("levels and seg_miles must have the same length")

    miles_per_level = {level: 0.0 for level in Level}
    unknown = 0.0
    known_miles = 0.0
    weighted_sum = 0.0
    max_level: int | None = None

    for level, miles in zip(levels, seg_miles):
        if level is None:
            unknown += miles
            continue
        level = Level(level)
        miles_per_level[level] += miles
        known_miles += miles
        weighted_sum += int(level) * miles
        if max_level is None or level > max_level:
            max_level = int(level)

    # No known checkpoints (or zero known miles): there is no average to show.
    avg_risk = None
    if known_miles > 0:
        avg_risk = round_half_up(weighted_sum / known_miles, AVG_DECIMALS)

    return {
        "no_travel_miles": round_half_up(miles_per_level[Level.NO_TRAVEL], MILES_DECIMALS),
        "severe_miles": round_half_up(miles_per_level[Level.SEVERE], MILES_DECIMALS),
        "high_miles": round_half_up(miles_per_level[Level.HIGH], MILES_DECIMALS),
        "moderate_miles": round_half_up(miles_per_level[Level.MODERATE], MILES_DECIMALS),
        "low_miles": round_half_up(miles_per_level[Level.LOW], MILES_DECIMALS),
        "unknown_miles": round_half_up(unknown, MILES_DECIMALS),
        "avg_risk": avg_risk,
        "max_risk": max_level,
    }


# ---------------------------------------------------------------------------
# Ranking and recommendation (section 9)
# ---------------------------------------------------------------------------

# Positions in the tuple returned by rank_key(). Used to build the reason text.
KEY_HAS_NO_TRAVEL = 0
KEY_NO_TRAVEL_MILES = 1
KEY_SEVERE_MILES = 2
KEY_HIGH_MILES = 3
KEY_AVG_RISK = 4
KEY_DURATION = 5
KEY_ID = 6


def rank_key(route: dict) -> tuple:
    """Sort key for a route. Smaller is better (sorted ascending).

    A. Routes with No Travel miles go last.
    B. Among those, fewer No Travel miles first.
    Then the brief's order: Severe miles, High miles, average risk, travel time.
    The route id is a stable final tie-break. Miles are compared at 0.1 mile and
    the average at 1 decimal (AVG_DECIMALS), the same numbers the user sees on
    the cards. route_stats() already rounds them; we round again here so the
    key is also correct for stats that come from somewhere else (the tests).
    """
    stats = route["stats"]
    avg = stats["avg_risk"]
    if avg is None:
        avg = UNKNOWN_AVG_RANK_VALUE
    return (
        stats["no_travel_miles"] > 0,
        round_half_up(stats["no_travel_miles"], MILES_DECIMALS),
        round_half_up(stats["severe_miles"], MILES_DECIMALS),
        round_half_up(stats["high_miles"], MILES_DECIMALS),
        round_half_up(avg, AVG_DECIMALS),
        route["duration_s"],
        route["id"],
    )


def rank_routes(routes: list[dict]) -> list[dict]:
    """Return a new list sorted best first.

    Each route dict gets "rank" (1..n) and "recommended" (True only for rank 1).
    The input list keeps its order; the route dicts themselves are updated.
    """
    ranked = sorted(routes, key=rank_key)
    position = 1
    for route in ranked:
        route["rank"] = position
        route["recommended"] = position == 1
        position += 1
    return ranked


def recommendation_status(stats: dict) -> str:
    """Status of the recommended route: "no_safe_route", "caution" or "ok"."""
    if stats["no_travel_miles"] > 0:
        return "no_safe_route"
    if stats["severe_miles"] > 0 or stats["high_miles"] > 0 or stats["unknown_miles"] > 0:
        return "caution"
    return "ok"


def format_duration(seconds: int) -> str:
    """Seconds as "13 h 10 min", rounded to the nearest minute (half up)."""
    minutes = (int(seconds) + SECONDS_PER_MINUTE // 2) // SECONDS_PER_MINUTE
    hours, mins = divmod(minutes, MINUTES_PER_HOUR)
    return f"{hours} h {mins} min"


def _format_avg(avg: float | None) -> str:
    """Average risk with 1 decimal, or "no data" when there is none."""
    if avg is None:
        return UNKNOWN_LABEL.lower()
    return f"{round_half_up(avg, AVG_DECIMALS):.{AVG_DECIMALS}f}"


def recommendation_reason(best: dict, runner_up: dict | None) -> str:
    """One sentence that says why the best route won against the rank-2 route.

    We find the first position in rank_key() where the two routes differ.
    If the best route has miles with no forecast, a note is added at the end.
    """
    best_stats = best["stats"]

    if runner_up is None:
        reason = "Only route available."
    else:
        other_stats = runner_up["stats"]
        best_key = rank_key(best)
        other_key = rank_key(runner_up)

        first_diff = None
        for position in range(KEY_ID):  # the id is not a real reason
            if best_key[position] != other_key[position]:
                first_diff = position
                break

        if first_diff == KEY_HAS_NO_TRAVEL:
            reason = "Only route(s) without No Travel segments."
        elif first_diff == KEY_NO_TRAVEL_MILES:
            a, b = best_key[first_diff], other_key[first_diff]
            reason = f"Fewest No Travel miles ({a:.1f} vs {b:.1f})."
        elif first_diff == KEY_SEVERE_MILES:
            a, b = best_key[first_diff], other_key[first_diff]
            reason = f"Fewest Severe miles ({a:.1f} vs {b:.1f})."
        elif first_diff == KEY_HIGH_MILES:
            a, b = best_key[first_diff], other_key[first_diff]
            reason = f"Same Severe miles; fewest High miles ({a:.1f} vs {b:.1f})."
        elif first_diff == KEY_AVG_RISK:
            a = _format_avg(best_stats["avg_risk"])
            b = _format_avg(other_stats["avg_risk"])
            reason = f"Same Severe and High miles; lowest average risk ({a} vs {b})."
        elif first_diff == KEY_DURATION:
            # Severe miles, High miles and the 1-decimal average are equal. Moderate
            # miles can still differ a little, so we say exactly what is the same.
            same = f"Same Severe and High miles and the same average risk ({_format_avg(best_stats['avg_risk'])})"
            a = format_duration(best["duration_s"])
            b = format_duration(runner_up["duration_s"])
            if a == b:
                # Less than a minute apart: both times would print the same.
                reason = f"{same}; about the same travel time ({a}); picked {best['label']}."
            else:
                reason = f"{same}; fastest ({a} vs {b})."
        else:
            reason = f"Routes are equal on every criterion; picked {best['label']}."

    unknown = best_stats["unknown_miles"]
    if unknown > 0:
        reason += f" {unknown:.1f} mi without forecast data."
    return reason
