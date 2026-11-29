"""Place checkpoints every N miles along a route and find the truck's ETA at each one.

Pure Python, no Django. Explained in docs/risk-logic.md section 14.

The ETA includes the rest breaks one driver must take (see rest_seconds()).
TomTom's travel time is driving time only.
"""

import logging
import math
from datetime import datetime, timedelta, timezone

from .geo import METERS_PER_MILE, Point, cumulative_m
from .timeutil import SECONDS_PER_HOUR

logger = logging.getLogger(__name__)

# If the last regular checkpoint is closer than this to the destination, drop it,
# so the route does not end with a tiny segment.
MIN_LAST_GAP_M = 0.1 * METERS_PER_MILE

Anchor = tuple[float, float]  # (distance from start in meters, seconds from departure)

# Rest breaks for one truck driver (US hours-of-service rules, simplified):
# - a 30-minute break after 8 hours of driving,
# - 10 hours off duty after 11 hours of driving (this also resets the 8-hour count).
# We leave out the 14-hour window (with these breaks the 11 hours are always
# reached first, after 11.5 hours) and the weekly 60/70-hour limits. We assume
# the driver starts the trip rested.
BREAK_AFTER_DRIVING_S = 8 * SECONDS_PER_HOUR
SHORT_BREAK_S = 30 * 60
MAX_DRIVING_PER_SHIFT_S = 11 * SECONDS_PER_HOUR
OFF_DUTY_S = 10 * SECONDS_PER_HOUR


def rest_seconds(driving_s: float) -> float:
    """Rest time the driver has taken before reaching this much driving time.

    Example: 11 h 50 min of driving = one full shift (8 h, 30 min break, 3 h,
    then 10 h off) plus 50 min, so the rest is 10 h 30 min. A break is only
    counted when more driving follows it, so exactly 11 h of driving has only
    the 30-minute break.
    """
    if driving_s <= 0:
        return 0.0
    finished_shifts = math.ceil(driving_s / MAX_DRIVING_PER_SHIFT_S) - 1
    rest = finished_shifts * (SHORT_BREAK_S + OFF_DUTY_S)
    driven_in_this_shift = driving_s - finished_shifts * MAX_DRIVING_PER_SHIFT_S
    if driven_in_this_shift > BREAK_AFTER_DRIVING_S:
        rest += SHORT_BREAK_S
    return float(rest)


def _tomtom_cumulative(points: list[Point], progress: list[dict]) -> list[float] | None:
    """Return TomTom's own cumulative distances, or None if we cannot use them.

    We use them only when progress has one entry for every point, every entry has
    distanceInMeters, and the distances never go down along the route.
    """
    n = len(points)
    if len(progress) != n:
        return None

    cum: list[float | None] = [None] * n
    for entry in progress:
        index = entry.get("pointIndex")
        distance = entry.get("distanceInMeters")
        if index is None or distance is None or not 0 <= index < n:
            return None
        cum[index] = float(distance)

    for i in range(n):
        if cum[i] is None:  # two entries had the same pointIndex, so one point is missing
            return None
        if i > 0 and cum[i] < cum[i - 1]:
            return None
    return cum


def _haversine_cumulative(points: list[Point], length_m: float) -> list[float]:
    """Return haversine cumulative distances, scaled so the last one equals length_m."""
    cum = cumulative_m(points)
    raw_total = cum[-1]
    if raw_total <= 0 or length_m <= 0:
        return [0.0] * len(points)
    scale = length_m / raw_total
    return [c * scale for c in cum]


def _time_anchors(cum: list[float], progress: list[dict], total_time_s: float) -> list[Anchor]:
    """Return (distance, time) anchors sorted by distance, starting at (0, 0) and ending at the destination.

    Anchors at the same distance are removed (we keep the first one), and an anchor
    whose time goes backwards or past the total time is skipped, so the times
    never go down. The two end anchors always win.
    """
    total = cum[-1]
    if not progress:
        logger.warning("Route has no progress data; ETA grows linearly with distance.")

    inner: list[Anchor] = []
    for entry in progress:
        index = entry.get("pointIndex")
        seconds = entry.get("travelTimeInSeconds")
        if index is None or seconds is None or not 0 <= index < len(cum):
            continue
        distance = cum[index]
        if 0 < distance < total:  # the start and end anchors are added below
            inner.append((distance, float(seconds)))
    inner.sort()

    anchors: list[Anchor] = [(0.0, 0.0)]
    for distance, seconds in inner:
        last_distance, last_seconds = anchors[-1]
        if distance == last_distance:
            continue
        if seconds < last_seconds or seconds > total_time_s:
            continue
        anchors.append((distance, seconds))
    anchors.append((total, float(total_time_s)))
    return anchors


def _targets(total_m: float, interval_miles: float) -> list[float]:
    """Return checkpoint distances in meters: every interval_miles, plus the destination."""
    step_m = interval_miles * METERS_PER_MILE
    targets: list[float] = []
    k = 0
    while k * step_m < total_m:
        targets.append(k * step_m)
        k += 1

    # Drop a regular target that sits almost on top of the destination (never drop mile 0).
    if len(targets) > 1 and total_m - targets[-1] < MIN_LAST_GAP_M:
        targets.pop()
    targets.append(total_m)
    return targets


def sample_checkpoints(
    points: list[Point],
    progress: list[dict],
    length_m: float,
    total_time_s: float,
    departure_utc: datetime,
    interval_miles: float,
) -> list[dict]:
    """Return checkpoints every interval_miles along the route.

    Each checkpoint is {"idx", "mile", "lat", "lon", "eta"}; mile is not rounded
    and eta is an aware UTC datetime. The first one is at mile 0 (eta = departure)
    and the last one is at the destination
    (eta = departure + total_time_s + rest_seconds(total_time_s)).
    """
    if not points:
        raise ValueError("points must not be empty")
    if interval_miles <= 0:
        raise ValueError("interval_miles must be greater than 0")
    if departure_utc.tzinfo is None:
        raise ValueError("departure_utc must be timezone-aware")
    departure = departure_utc.astimezone(timezone.utc)

    # Step 1: cumulative distance of every point, in meters.
    cum = _tomtom_cumulative(points, progress)
    if cum is None:
        cum = _haversine_cumulative(points, length_m)
    total = cum[-1]

    # A route with one point or zero length gets a single checkpoint at the start.
    if len(points) < 2 or total <= 0:
        lat, lon = points[0]
        return [{"idx": 0, "mile": 0.0, "lat": lat, "lon": lon, "eta": departure}]

    # Steps 2 and 3: time anchors and target distances.
    anchors = _time_anchors(cum, progress, total_time_s)
    targets = _targets(total, interval_miles)

    # Step 4: walk the polyline once. Targets only go up, so the pointers only go up.
    checkpoints = []
    i = 0  # polyline segment: cum[i] <= d <= cum[i + 1]
    j = 0  # anchor pair: anchors[j][0] <= d <= anchors[j + 1][0]
    for idx, d in enumerate(targets):
        while i < len(cum) - 2 and cum[i + 1] < d:
            i += 1
        seg_len = cum[i + 1] - cum[i]
        f = 0.0 if seg_len <= 0 else (d - cum[i]) / seg_len
        f = min(1.0, max(0.0, f))
        lat = points[i][0] * (1 - f) + points[i + 1][0] * f
        lon = points[i][1] * (1 - f) + points[i + 1][1] * f

        while j < len(anchors) - 2 and anchors[j + 1][0] < d:
            j += 1
        d0, t0 = anchors[j]
        d1, t1 = anchors[j + 1]
        span = d1 - d0
        g = 0.0 if span <= 0 else (d - d0) / span
        g = min(1.0, max(0.0, g))
        driving_s = t0 * (1 - g) + t1 * g
        seconds = driving_s + rest_seconds(driving_s)

        # Step 5: output.
        checkpoints.append(
            {
                "idx": idx,
                "mile": d / METERS_PER_MILE,
                "lat": lat,
                "lon": lon,
                "eta": departure + timedelta(seconds=seconds),
            }
        )
    return checkpoints
