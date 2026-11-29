"""Via-waypoint fallback when TomTom returns fewer than 3 truck routes.

Algorithm (tuned with real TomTom answers on Dallas -> Denver; README section 3):
1. Make up to 3 via points:
   a. the straight-line midpoint between origin and destination,
   b. that midpoint moved to the right of the travel direction,
   c. that midpoint moved to the left.
   The side offset is 12% of the straight-line distance, clamped to 40-120 km.
   Why the straight-line midpoint first: the fastest truck route often bends
   far away from the straight line (Dallas -> Denver goes north through
   Kansas). A route forced through the middle is then a real, different
   corridor. Points moved sideways from the fastest route's middle mostly
   came back to the same highway (more than 80% overlap) in our tests.
2. Ask TomTom for origin -> via -> destination (no alternatives), one via at
   a time. NoRoute just moves on to the next via point. So at most 3 extra calls.
3. Accept a candidate only if it overlaps every accepted route by less than
   80% AND its travel time is at most 1.5 times the fastest route.
4. Stop at 3 routes. Never invent a route: if we still have fewer than 3, we
   return what we have. plan.py writes the warnings, because it knows the
   route labels (Route A, B, C).
"""

import logging
import math
from datetime import datetime

from planner.errors import NoRoute, RateLimited, UpstreamError
from planner.services import tomtom
from planner.services.geo import Point, bearing_deg, cumulative_m, haversine_m, interpolate_along, offset_point

logger = logging.getLogger(__name__)

TARGET_ROUTES = 3
SIDE_TURNS_DEG = (90.0, -90.0)  # right and left of the travel direction
OFFSET_SHARE = 0.12  # 12% of the straight-line distance
MIN_OFFSET_M = 40_000.0
MAX_OFFSET_M = 120_000.0
VIA_DECIMALS = 4  # about 11 m, enough for a via point

MAX_OVERLAP = 0.8  # accept only if overlap < 80%
MAX_TIME_FACTOR = 1.5  # accept only if time <= 1.5 x the fastest

OVERLAP_CELL_DEG = 0.01  # about 1.1 km
OVERLAP_SAMPLE_STEP_M = 5_000.0  # candidate is sampled every 5 km
# The accepted route is walked in small steps, so a long straight segment
# (TomTom can send points several km apart) still fills every cell it crosses.
ROUTE_FILL_STEP_M = 500.0


# ---------------------------------------------------------------------------
# Overlap check
# ---------------------------------------------------------------------------


def _cell(point: Point) -> tuple[int, int]:
    """Integer index of the 0.01-degree cell nearest to the point."""
    row = math.floor(point[0] / OVERLAP_CELL_DEG + 0.5)
    col = math.floor(point[1] / OVERLAP_CELL_DEG + 0.5)
    return (row, col)


def _samples(points: list[Point], step_m: float) -> list[Point]:
    """Points every step_m meters along the line, plus the last point."""
    if not points:
        return []
    cum = cumulative_m(points)
    total = cum[-1]
    samples = []
    distance = 0.0
    while distance < total:
        samples.append(interpolate_along(points, cum, distance))
        distance += step_m
    samples.append(points[-1])
    return samples


def route_cells(points: list[Point]) -> set[tuple[int, int]]:
    """All cells the route passes through, plus their 8 neighbours.

    The neighbours allow for small shifts between two lines that are really
    the same road.
    """
    cells = set()
    for point in list(points) + _samples(points, ROUTE_FILL_STEP_M):
        row, col = _cell(point)
        for d_row in (-1, 0, 1):
            for d_col in (-1, 0, 1):
                cells.add((row + d_row, col + d_col))
    return cells


def overlap(candidate_points: list[Point], accepted_points: list[Point]) -> float:
    """Share (0.0 to 1.0) of the candidate's 5 km samples that lie on the accepted route."""
    samples = _samples(candidate_points, OVERLAP_SAMPLE_STEP_M)
    if not samples:
        return 0.0
    cells = route_cells(accepted_points)
    inside = 0
    for sample in samples:
        if _cell(sample) in cells:
            inside += 1
    return inside / len(samples)


def is_acceptable(candidate: dict, accepted: list[dict], fastest_time_s: float) -> bool:
    """A candidate must be at most 1.5x slower than the fastest route and overlap every accepted route < 80%."""
    if candidate["travel_time_s"] > MAX_TIME_FACTOR * fastest_time_s:
        return False
    for route in accepted:
        if overlap(candidate["points"], route["points"]) >= MAX_OVERLAP:
            return False
    return True


# ---------------------------------------------------------------------------
# Via points
# ---------------------------------------------------------------------------


def via_offset_m(origin: Point, dest: Point) -> float:
    """12% of the straight-line distance, clamped to 40-120 km."""
    offset = OFFSET_SHARE * haversine_m(origin, dest)
    return min(MAX_OFFSET_M, max(MIN_OFFSET_M, offset))


def via_point(middle: Point, travel_bearing: float, turn_deg: float, distance_m: float) -> Point:
    """The point distance_m away from middle, at right angles to the travel direction."""
    lat, lon = offset_point(middle, (travel_bearing + turn_deg) % 360.0, distance_m)
    return (round(lat, VIA_DECIMALS), round(lon, VIA_DECIMALS))


def straight_line_midpoint(origin: Point, dest: Point) -> Point:
    """The point halfway along the great circle from origin to destination."""
    half_m = haversine_m(origin, dest) / 2
    lat, lon = offset_point(origin, bearing_deg(origin, dest), half_m)
    return (round(lat, VIA_DECIMALS), round(lon, VIA_DECIMALS))


def via_candidates(origin: Point, dest: Point) -> list[Point]:
    """The via points to try, in order: the midpoint, then right of it, then left of it."""
    middle = straight_line_midpoint(origin, dest)
    travel_bearing = bearing_deg(origin, dest)
    offset_m = via_offset_m(origin, dest)
    candidates = [middle]
    for turn_deg in SIDE_TURNS_DEG:
        candidates.append(via_point(middle, travel_bearing, turn_deg, offset_m))
    return candidates


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def ensure_three(
    primary_routes: list[dict],
    origin: Point,
    dest: Point,
    departure_utc: datetime,
    depart_now: bool,
    vehicle_weight_kg: int,
) -> list[dict]:
    """Return up to 3 distinct routes.

    TomTom routes keep their order and get source "tomtom". Extra routes from
    the fallback come last with source "via_waypoint" and their via point.
    """
    routes = []
    for route in primary_routes:
        routes.append({**route, "source": "tomtom", "via": None})

    if len(routes) >= TARGET_ROUTES or not routes:
        return routes

    fastest_time_s = min(route["travel_time_s"] for route in routes)

    for via in via_candidates(origin, dest):
        if len(routes) >= TARGET_ROUTES:
            break
        try:
            found = tomtom.calculate_routes(
                origin, dest, departure_utc, depart_now, vehicle_weight_kg, via=via, max_alternatives=0
            )
        except NoRoute:
            continue  # no truck road near this via point; try the next one
        except (UpstreamError, RateLimited) as error:
            # The fallback is a bonus. A failure here must not fail the whole plan.
            logger.warning("Via-waypoint fallback stopped: %s", error.message)
            break
        if found and is_acceptable(found[0], routes, fastest_time_s):
            routes.append({**found[0], "source": "via_waypoint", "via": {"lat": via[0], "lon": via[1]}})
    return routes
