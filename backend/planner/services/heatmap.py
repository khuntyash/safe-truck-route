"""Weather heatmap along the trip corridor.

Pure Python, no Django. Explained in docs/risk-logic.md section 10.

Two steps:
1. build_corridor_cells(): which square cells cover the corridor around the routes.
2. build_grid(): the risk of every cell at every hour of a 49-hour window
   (hour 0 = now, or the departure hour when the departure is more than 48 h
   away), using the same classify() as the checkpoints and the user's load.

Watch the point order: heatmap cells are [lon, lat] (GeoJSON order, for the map),
but weather series are keyed by (lat, lon) tuples, like every other point here.
"""

from .geo import Point, bearing_deg, cumulative_m, interpolate_along, offset_point, snap
from .hour_pick import pick_values
from .risk import classify
from .timeutil import SECONDS_PER_HOUR, iso_utc_from_unix

SAMPLE_STEP_M = 25_000.0  # sample each route every 25 km
# Perpendicular offsets from the route (meters). Negative = left, positive = right.
OFFSETS_M = (-50_000.0, -25_000.0, 0.0, 25_000.0, 50_000.0)
# The local direction of the route is measured over this short distance.
LOCAL_BEARING_STEP_M = 1_000.0
RIGHT_ANGLE_DEG = 90.0

# Cell sizes in degrees, finest first. Every size is a multiple of 0.25, so
# every cell center is also a point of the 0.25-degree weather grid and shares
# its cache with the checkpoints.
CELL_SIZES_DEG = (0.5, 1.0, 2.0)
FINE_CELL_DEG = CELL_SIZES_DEG[0]
COARSE_CELL_DEG = CELL_SIZES_DEG[1]
LARGEST_CELL_DEG = CELL_SIZES_DEG[-1]
# Our first plan allowed 150 cells. A Dallas-Denver plan (3 routes) needs about
# 160-170 cells at 0.5 degree, which then fell back to coarse 1.0-degree cells.
# 220 keeps the main demo trips sharp and still leaves room in the weather
# budget for the checkpoint points.
MAX_CELLS = 220
COARSE_WARNING = "Heatmap is coarse (2-degree cells) on this long trip."

HOURS = 49  # hour 0 up to hour 48
NO_DATA = -1  # risk value for "no data" inside heatmap arrays
WINDOW_STARTS_NOW = "now"
WINDOW_STARTS_AT_DEPARTURE = "departure"

Cell = tuple[float, float]  # (lon, lat) cell center


def _sample_distances(total_m: float) -> list[float]:
    """Distances every SAMPLE_STEP_M along a route, plus the end of the route."""
    distances = []
    d = 0.0
    while d < total_m:
        distances.append(d)
        d += SAMPLE_STEP_M
    distances.append(total_m)
    return distances


def _local_bearing(points: list[Point], cum: list[float], d: float) -> float:
    """Direction of the route around distance d (0 = north, 90 = east)."""
    total = cum[-1]
    start = max(0.0, min(d, total - LOCAL_BEARING_STEP_M))
    end = min(total, start + LOCAL_BEARING_STEP_M)
    a = interpolate_along(points, cum, start)
    b = interpolate_along(points, cum, end)
    return bearing_deg(a, b)


def corridor_points(route_points_list: list[list[Point]]) -> list[Point]:
    """All (lat, lon) points of the corridor: every 25 km, at -50/-25/0/+25/+50 km sideways."""
    result: list[Point] = []
    for points in route_points_list:
        if not points:
            continue
        if len(points) == 1:
            result.append(points[0])
            continue
        cum = cumulative_m(points)
        if cum[-1] <= 0:
            result.append(points[0])
            continue
        for d in _sample_distances(cum[-1]):
            center = interpolate_along(points, cum, d)
            bearing = _local_bearing(points, cum, d)
            for offset in OFFSETS_M:
                if offset == 0:
                    result.append(center)
                elif offset > 0:
                    result.append(offset_point(center, (bearing + RIGHT_ANGLE_DEG) % 360.0, offset))
                else:
                    result.append(offset_point(center, (bearing - RIGHT_ANGLE_DEG) % 360.0, -offset))
    return result


def _cells_for(points: list[Point], cell_deg: float) -> list[Cell]:
    """Snap every point to a cell center, remove duplicates, sort by (lat, lon)."""
    unique: set[Point] = set()
    for lat, lon in points:
        unique.add(snap(lat, lon, cell_deg))
    ordered = sorted(unique)  # (lat, lon) tuples sort by lat first, then lon
    return [(lon, lat) for lat, lon in ordered]


def build_corridor_cells(
    route_points_list: list[list[Point]],
    min_cell_deg: float = FINE_CELL_DEG,
) -> tuple[list[Cell], float, list[str]]:
    """Return (cells, cell_deg, warnings) for the corridor around all routes.

    cells are [lon, lat] centers sorted by (lat, lon), so the order is stable and
    the index can be the feature id on the map.
    We try the sizes in CELL_SIZES_DEG (0.5, 1.0, 2.0), starting at min_cell_deg,
    and keep the first one that gives at most MAX_CELLS (220) cells. If even
    2.0 degrees gives more, we keep 2.0. 2-degree cells get a "coarse" warning.
    plan.py passes a bigger min_cell_deg when the weather budget is short.
    """
    points = corridor_points(route_points_list)
    warnings: list[str] = []

    sizes = [size for size in CELL_SIZES_DEG if size >= min_cell_deg]
    if not sizes:
        sizes = [LARGEST_CELL_DEG]
    cell_deg = sizes[0]
    cells = _cells_for(points, cell_deg)
    for size in sizes[1:]:
        if len(cells) <= MAX_CELLS:
            break
        cell_deg = size
        cells = _cells_for(points, cell_deg)

    if cell_deg == LARGEST_CELL_DEG:
        warnings.append(COARSE_WARNING)
    return cells, cell_deg, warnings


def cell_weather_point(cell: Cell) -> Point:
    """The (lat, lon) weather point of a [lon, lat] cell: its center."""
    lon, lat = cell
    return (lat, lon)


def floor_to_hour(unix: int | float) -> int:
    """Unix seconds rounded down to the full hour."""
    return int(unix) // SECONDS_PER_HOUR * SECONDS_PER_HOUR


def departure_offset_h(start_unix: int, departure_unix: int) -> int | None:
    """Whole hours from the heatmap start to the departure (rounded down), or None if not in 0..48."""
    offset = (int(departure_unix) - int(start_unix)) // SECONDS_PER_HOUR
    if offset < 0 or offset > HOURS - 1:
        return None
    return offset


def window_start(now_unix: int | float, departure_unix: int | float) -> tuple[int, str]:
    """Return (start_unix, "now" or "departure") for the 49-hour heatmap window.

    Normally hour 0 is now (floored to the hour), like a weather app, and the
    departure is marked on the slider. When the departure is more than 48 hours
    away, a window that starts now would show nothing of the trip, so the window
    starts at the departure hour instead (the forecast covers 10 days).
    """
    start_now = floor_to_hour(now_unix)
    if departure_offset_h(start_now, int(departure_unix)) is None and departure_unix > start_now:
        return floor_to_hour(departure_unix), WINDOW_STARTS_AT_DEPARTURE
    return start_now, WINDOW_STARTS_NOW


def build_grid(
    cells: list[Cell],
    cell_deg: float,
    series_by_point: dict[Point, dict],
    start_unix: int,
    load_lb: int,
    departure_unix: int,
    starts_at: str = WINDOW_STARTS_NOW,
) -> dict:
    """Return the "heatmap" JSON of the plan response.

    starts_at says what hour 0 is: "now" or "departure" (see window_start()).

    risk[h][i] is the risk of cell i at start + h hours (-1 = no data).
    wind[h][i], rain[h][i] and snow[h][i] are the rounded values that were
    classified (None = no data). At an exact hour the hour pick uses that hour.
    """
    risk_rows: list[list[int]] = []
    wind_rows: list[list[float | None]] = []
    rain_rows: list[list[float | None]] = []
    snow_rows: list[list[float | None]] = []

    for h in range(HOURS):
        moment = start_unix + h * SECONDS_PER_HOUR
        risk_row: list[int] = []
        wind_row: list[float | None] = []
        rain_row: list[float | None] = []
        snow_row: list[float | None] = []
        for cell in cells:
            series = series_by_point.get(cell_weather_point(cell))
            values = pick_values(series, moment) if series is not None else None
            if values is None:
                risk_row.append(NO_DATA)
                wind_row.append(None)
                rain_row.append(None)
                snow_row.append(None)
                continue
            wind, _gust, rain, snow = values
            result = classify(wind, rain, snow, load_lb)
            risk_row.append(NO_DATA if result.level is None else int(result.level))
            wind_row.append(result.wind_mph)
            rain_row.append(result.rain_in_hr)
            snow_row.append(result.snow_in_hr)
        risk_rows.append(risk_row)
        wind_rows.append(wind_row)
        rain_rows.append(rain_row)
        snow_rows.append(snow_row)

    return {
        "cell_deg": cell_deg,
        "start_iso": iso_utc_from_unix(start_unix),
        "window_start": starts_at,
        "hours": HOURS,
        "departure_offset_h": departure_offset_h(start_unix, departure_unix),
        "cells": [[lon, lat] for lon, lat in cells],
        "risk": risk_rows,
        "wind": wind_rows,
        "rain": rain_rows,
        "snow": snow_rows,
    }
