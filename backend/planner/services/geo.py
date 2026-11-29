"""Small geometry helpers on the Earth's surface.

Pure Python, no Django. Every point is a (lat, lon) tuple in degrees.
"""

import math
from bisect import bisect_right

Point = tuple[float, float]

EARTH_RADIUS_M = 6371008.8  # mean Earth radius in meters
METERS_PER_MILE = 1609.344

DEFAULT_MIN_STEP_M = 500.0
DEFAULT_MAX_POINTS = 2000
DEFAULT_SNAP_DEG = 0.25
SNAP_DECIMALS = 4  # removes float noise like 32.750000000000004


def haversine_m(a: Point, b: Point) -> float:
    """Return the great-circle distance in meters between points a and b."""
    lat1 = math.radians(a[0])
    lat2 = math.radians(b[0])
    d_lat = lat2 - lat1
    d_lon = math.radians(b[1] - a[1])
    h = math.sin(d_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(d_lon / 2) ** 2
    h = min(1.0, h)  # float noise can push h a tiny bit above 1
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(h))


def bearing_deg(a: Point, b: Point) -> float:
    """Return the start direction from a to b in degrees: 0 = north, 90 = east, in [0, 360)."""
    lat1 = math.radians(a[0])
    lat2 = math.radians(b[0])
    d_lon = math.radians(b[1] - a[1])
    x = math.sin(d_lon) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(d_lon)
    angle = math.degrees(math.atan2(x, y))
    return angle % 360.0


def offset_point(p: Point, bearing: float, distance_m: float) -> Point:
    """Return the point reached by moving distance_m meters from p in the given direction."""
    lat1 = math.radians(p[0])
    lon1 = math.radians(p[1])
    theta = math.radians(bearing)
    delta = distance_m / EARTH_RADIUS_M  # angle at the Earth's center

    lat2 = math.asin(
        math.sin(lat1) * math.cos(delta) + math.cos(lat1) * math.sin(delta) * math.cos(theta)
    )
    lon2 = lon1 + math.atan2(
        math.sin(theta) * math.sin(delta) * math.cos(lat1),
        math.cos(delta) - math.sin(lat1) * math.sin(lat2),
    )
    lon_deg = (math.degrees(lon2) + 540.0) % 360.0 - 180.0  # keep lon in [-180, 180)
    return (math.degrees(lat2), lon_deg)


def cumulative_m(points: list[Point]) -> list[float]:
    """Return the distance in meters from the first point to each point, starting with 0.0."""
    if not points:
        return []
    cum = [0.0]
    for i in range(1, len(points)):
        cum.append(cum[-1] + haversine_m(points[i - 1], points[i]))
    return cum


def interpolate_along(points: list[Point], cum: list[float], d_m: float) -> Point:
    """Return the point that is d_m meters along the polyline.

    cum is the cumulative distance list for points (see cumulative_m).
    A distance before the start or after the end gives the first or last point.
    """
    if not points:
        raise ValueError("points must not be empty")
    if d_m <= cum[0]:
        return points[0]
    if d_m >= cum[-1]:
        return points[-1]

    # i is the last index with cum[i] <= d_m, so the point lies between i and i + 1.
    i = bisect_right(cum, d_m) - 1
    seg_len = cum[i + 1] - cum[i]
    f = 0.0 if seg_len <= 0 else (d_m - cum[i]) / seg_len
    lat = points[i][0] * (1 - f) + points[i + 1][0] * f
    lon = points[i][1] * (1 - f) + points[i + 1][1] * f
    return (lat, lon)


def simplify(
    points: list[Point],
    min_step_m: float = DEFAULT_MIN_STEP_M,
    max_points: int = DEFAULT_MAX_POINTS,
) -> list[Point]:
    """Return fewer points for drawing a line on the map.

    Step 1: keep a point only if it is at least min_step_m from the last kept point.
    Step 2: if there are still more than max_points, keep evenly spaced points.
    The first and the last point are always kept.
    """
    if max_points < 2:
        raise ValueError("max_points must be at least 2")
    if len(points) <= 2:
        return list(points)

    kept = [points[0]]
    for p in points[1:-1]:
        if haversine_m(kept[-1], p) >= min_step_m:
            kept.append(p)
    kept.append(points[-1])

    if len(kept) <= max_points:
        return kept

    # Pick max_points indexes spread evenly from 0 to last (integer math, so no float error).
    last = len(kept) - 1
    result = []
    for k in range(max_points):
        index = k * last // (max_points - 1)
        result.append(kept[index])
    return result


def snap(lat: float, lon: float, deg: float = DEFAULT_SNAP_DEG) -> Point:
    """Move a point to the nearest point of a fixed grid with step deg degrees.

    Uses floor(x / deg + 0.5) * deg, so a value exactly halfway always goes up.
    """
    snapped_lat = math.floor(lat / deg + 0.5) * deg
    snapped_lon = math.floor(lon / deg + 0.5) * deg
    return (round(snapped_lat, SNAP_DECIMALS), round(snapped_lon, SNAP_DECIMALS))


def unique_points(points: list[Point]) -> list[Point]:
    """Remove duplicate points but keep the first-seen order."""
    result: list[Point] = []
    seen: set[Point] = set()
    for point in points:
        if point not in seen:
            seen.add(point)
            result.append(point)
    return result
