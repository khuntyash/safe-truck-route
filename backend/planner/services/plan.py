"""Build the full plan response: routes, checkpoints, risk, ranking and heatmap.

- assemble_plan() is pure: no network and it reads no Django settings. It gets the parsed
  routes and a series_for(points) function. The app passes weather.get_series;
  the sample-plan script and the tests pass fake weather.
- build_plan() does the network part (TomTom), then calls assemble_plan().
- Browser weather fallback: when the server cannot download the forecast,
  weather_request_for() says which points and hours the browser must download
  (the API answers 409 WEATHER_NEEDED). The browser sends the same plan again
  with the forecast, and browser_series_for() turns it into normal series.

The output JSON is described in README section 2 and docs/risk-logic.md;
frontend/src/types.ts has the same shape in TypeScript.
"""

import logging
import math
import string
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from django.conf import settings

from planner.errors import PlanValidationError, RateLimited, UpstreamError, WeatherNeeded

from . import alternatives, heatmap, tomtom, weather
from .checkpoints import rest_seconds, sample_checkpoints
from .geo import Point, simplify, snap, unique_points
from .hour_pick import pick_values
from .risk import (
    classify,
    level_label,
    rank_routes,
    recommendation_reason,
    recommendation_status,
    round_half_up,
    route_stats,
    segment_miles,
)
from .timeutil import ISO_UTC_FORMAT, SECONDS_PER_HOUR, iso_utc

logger = logging.getLogger(__name__)

SeriesFor = Callable[[list[Point]], dict[Point, dict]]

INTERVAL_CHOICES = (10, 25, 50)  # checkpoint interval in miles (serializers.py uses this too)

# Weather points are checkpoints snapped to a grid. We use the finest grid that
# needs at most MAX_LATTICE_POINTS points. 0.5 and 1.0 are multiples of 0.25, so
# all grids share one cache. A coarser grid is only needed on very long trips
# (for example Seattle -> Miami at 10 or 25 miles), so every interval works.
WEATHER_GRID_STEPS_DEG = (0.25, 0.5, 1.0)
LATTICE_DEG = WEATHER_GRID_STEPS_DEG[0]
MAX_LATTICE_POINTS = 300
KM_PER_DEGREE = 111  # one degree of latitude is about 111 km


def too_many_points_message(interval_miles: int) -> str:
    """Error text when a trip needs more than 300 weather points even on the 1-degree grid.

    It only suggests intervals that are larger than the one the user picked.
    """
    larger = [str(m) for m in INTERVAL_CHOICES if m > interval_miles]
    if not larger:
        return "This trip is too long for the free weather tier. Choose a shorter trip."
    return (
        f"This trip is too long for {interval_miles}-mile checkpoints on the free weather tier. "
        f"Choose {' or '.join(larger)} miles."
    )


COARSE_WEATHER_WARNING = (
    "Long trip: weather points are {deg} degrees apart (about {km} km) instead of 0.25, "
    "to stay inside the free weather limit."
)
HEATMAP_RATE_LIMITED_WARNING = "Heatmap skipped because the weather limit was close. Plan again in {seconds} s."
HEATMAP_BIGGER_CELLS_WARNING = "Heatmap uses bigger cells, because the weather limit was close."
HEATMAP_UPSTREAM_WARNING = "Heatmap skipped because the weather service did not answer."

LB_TO_KG = 0.45359237

# Where the weather of a plan came from (the "weather_source" field).
WEATHER_FROM_SERVER = "server"
WEATHER_FROM_BROWSER = "browser"
WEATHER_SYNTHETIC = "synthetic"

# Rounding of output numbers. Every distance (mile, segment_miles, distance_mi)
# has 1 decimal. Route stats are summed
# from the UNROUNDED segment miles, so this rounding never changes the ranking.
DISTANCE_DECIMALS = 1
WEATHER_WIND_DECIMALS = 1  # used for gust; risk.classify already rounds wind, rain, snow
COORD_DECIMALS = 5


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _whole_second(moment: datetime) -> datetime:
    """Round a datetime to the nearest whole second (half up)."""
    unix = math.floor(moment.timestamp() + 0.5)
    return datetime.fromtimestamp(unix, tz=timezone.utc)


def route_label(index: int) -> str:
    """0 -> "Route A", 1 -> "Route B", 2 -> "Route C"."""
    return f"Route {string.ascii_uppercase[index]}"


def _join_labels(labels: list[str]) -> str:
    """["Route B"] -> "Route B"; ["Route B", "Route C"] -> "Routes B and C"."""
    if len(labels) == 1:
        return labels[0]
    letters = [label.removeprefix("Route ") for label in labels]
    return "Routes " + ", ".join(letters[:-1]) + " and " + letters[-1]


def route_warnings(routes: list[dict]) -> list[str]:
    """Warnings about the routes themselves, using their labels.

    - "TomTom returned 2 routes; Route C is a detour via a waypoint."
    - "Only 2 distinct truck routes were found."
    """
    tomtom_count = 0
    detour_labels: list[str] = []
    for route in routes:
        if route["source"] == "via_waypoint":
            detour_labels.append(route["label"])
        else:
            tomtom_count += 1

    warnings: list[str] = []
    if detour_labels:
        routes_word = "route" if tomtom_count == 1 else "routes"
        if len(detour_labels) == 1:
            tail = "is a detour via a waypoint."
        else:
            tail = "are detours via waypoints."
        warnings.append(f"TomTom returned {tomtom_count} {routes_word}; {_join_labels(detour_labels)} {tail}")
    if len(routes) < alternatives.TARGET_ROUTES:
        was_word = "route was" if len(routes) == 1 else "routes were"
        warnings.append(f"Only {len(routes)} distinct truck {was_word} found.")
    return warnings


# ---------------------------------------------------------------------------
# Checkpoints with weather and risk
# ---------------------------------------------------------------------------


def _lattice_points(all_checkpoints: list[list[dict]], grid_deg: float) -> list[Point]:
    """The unique weather grid points of every checkpoint (first-seen order)."""
    snapped: list[Point] = []
    for checkpoints in all_checkpoints:
        for cp in checkpoints:
            snapped.append(snap(cp["lat"], cp["lon"], grid_deg))
    return unique_points(snapped)


def choose_weather_grid(all_checkpoints: list[list[dict]], interval_miles: int) -> tuple[float, list[Point]]:
    """Return (grid_deg, weather points): the finest grid with at most 300 points.

    Raises PlanValidationError only when even the 1-degree grid needs more than
    300 points (no trip inside the US is that long).
    """
    for grid_deg in WEATHER_GRID_STEPS_DEG:
        lattice = _lattice_points(all_checkpoints, grid_deg)
        if len(lattice) <= MAX_LATTICE_POINTS:
            return grid_deg, lattice
    raise PlanValidationError(too_many_points_message(interval_miles), field="interval_miles")


def _checkpoint_output(cp: dict, seg_miles: float, series: dict | None, load_lb: int) -> dict:
    """One checkpoint in the API shape, with its weather and risk.

    The ETA is rounded to a whole second first, and that same moment is used for
    the hour pick and for eta_iso, so the shown time always matches the weather.
    """
    eta = _whole_second(cp["eta"])
    values = pick_values(series, eta.timestamp()) if series is not None else None

    gust = None
    if values is None:
        result = classify(None, None, None, load_lb)
    else:
        wind, gust_raw, rain, snow = values
        result = classify(wind, rain, snow, load_lb)
        if gust_raw is not None:
            gust = round_half_up(gust_raw, WEATHER_WIND_DECIMALS)

    def as_int(level):
        return None if level is None else int(level)

    return {
        "idx": cp["idx"],
        "mile": round_half_up(cp["mile"], DISTANCE_DECIMALS),
        "segment_miles": round_half_up(seg_miles, DISTANCE_DECIMALS),
        "lat": round(cp["lat"], COORD_DECIMALS),
        "lon": round(cp["lon"], COORD_DECIMALS),
        "eta_iso": iso_utc(eta),
        "wind_mph": result.wind_mph,
        "gust_mph": gust,
        "rain_in_hr": result.rain_in_hr,
        "snow_in_hr": result.snow_in_hr,
        "wind_level": as_int(result.wind_level),
        "rain_level": as_int(result.rain_level),
        "snow_level": as_int(result.snow_level),
        "risk": as_int(result.level),
        "risk_label": level_label(result.level),
        "limiting": list(result.limiting),
        "load_rule": result.load_rule,
        "no_data": result.no_data,
    }


def _geometry(points: list[Point]) -> dict:
    """Simplified GeoJSON LineString for drawing ([lon, lat], 5 decimals)."""
    coordinates = []
    for lat, lon in simplify(points):
        coordinates.append([round(lon, COORD_DECIMALS), round(lat, COORD_DECIMALS)])
    return {"type": "LineString", "coordinates": coordinates}


# ---------------------------------------------------------------------------
# Heatmap
# ---------------------------------------------------------------------------


def _build_heatmap(
    routes: list[dict],
    series_by_point: dict[Point, dict],
    series_for: SeriesFor,
    now_utc: datetime,
    load_lb: int,
    departure: datetime,
    warnings: list[str],
) -> dict | None:
    """Heatmap JSON, or None (plus a warning) when its weather cannot be fetched.

    Only the cell centers that the checkpoints did not already fetch are requested.
    If the weather budget is too short for them (RateLimited), we try again with
    bigger cells, which need fewer new points: 0.5 -> 1.0 -> 2.0 degrees. Our
    budget check runs before any HTTP call, so a refused try costs nothing.
    Why: on a long trip the checkpoints can use most of the 400 points per
    minute, and the user should still see a heatmap on the first plan.
    """
    route_points = [route["points"] for route in routes]
    start_unix, starts_at = heatmap.window_start(now_utc.timestamp(), departure.timestamp())

    budget_error: RateLimited | None = None
    tried_deg = 0.0
    for min_cell_deg in heatmap.CELL_SIZES_DEG:
        if min_cell_deg <= tried_deg:
            continue  # build_corridor_cells already moved past this size
        cells, cell_deg, cell_warnings = heatmap.build_corridor_cells(route_points, min_cell_deg)
        tried_deg = cell_deg

        missing: list[Point] = []
        for cell in cells:
            point = heatmap.cell_weather_point(cell)
            if point not in series_by_point:
                missing.append(point)

        try:
            fetched = series_for(missing) if missing else {}
        except RateLimited as error:
            budget_error = error
            continue  # try bigger cells
        except UpstreamError:
            warnings.append(HEATMAP_UPSTREAM_WARNING)
            return None

        if budget_error is not None:
            warnings.append(HEATMAP_BIGGER_CELLS_WARNING)
        else:
            warnings.extend(cell_warnings)
        all_series = {**series_by_point, **fetched}
        return heatmap.build_grid(
            cells, cell_deg, all_series, start_unix, load_lb, int(departure.timestamp()), starts_at
        )

    # Even the biggest cells did not fit in the weather budget.
    warnings.append(HEATMAP_RATE_LIMITED_WARNING.format(seconds=budget_error.retry_after_s))
    return None


# ---------------------------------------------------------------------------
# assemble_plan (pure)
# ---------------------------------------------------------------------------


def assemble_plan(
    req: dict,
    routes: list[dict],
    series_for: SeriesFor,
    now_utc: datetime,
) -> dict:
    """Turn parsed routes + weather into the plan JSON.

    req keys: origin, destination ({label, lat, lon}), departure_utc (aware),
    depart_now, load_lb, interval_miles, vehicle_weight_kg, assumed_tare_kg,
    synthetic_weather, and optional weather_source ("server", "browser" or
    "synthetic"; without it: "synthetic" when synthetic_weather is true, else "server").
    routes: parsed TomTom routes with "source" and "via", in TomTom order with
    fallback routes last. They get ids 0, 1, 2 and labels Route A, B, C.

    Raises PlanValidationError when the checkpoints need more than 300 weather
    points even on the 1-degree grid. RateLimited / UpstreamError from the
    checkpoint weather go up to the caller; for the heatmap they only give a
    heatmap with bigger cells, or heatmap None, and a warning.
    """
    if not routes:
        raise ValueError("assemble_plan needs at least one route")

    load_lb = req["load_lb"]
    interval_miles = req["interval_miles"]
    # Whole seconds, so the first ETA equals the shown departure exactly.
    departure = _whole_second(req["departure_utc"])

    labelled = []
    for index, route in enumerate(routes):
        item = dict(route)
        item["id"] = index
        item["label"] = route_label(index)
        item["source"] = route.get("source", "tomtom")
        item["via"] = route.get("via")
        labelled.append(item)

    # Step 1: checkpoints on the full polyline (miles not rounded yet).
    # Their ETAs include the driver's rest breaks (checkpoints.rest_seconds).
    started = time.monotonic()
    all_checkpoints = []
    for route in labelled:
        all_checkpoints.append(
            sample_checkpoints(
                route["points"], route["progress"], route["length_m"], route["travel_time_s"],
                departure, interval_miles,
            )
        )

    # Step 2: weather points on the finest grid that fits the free-tier limit.
    all_warnings = route_warnings(labelled)
    grid_deg, lattice = choose_weather_grid(all_checkpoints, interval_miles)
    if grid_deg != LATTICE_DEG:
        all_warnings.append(COARSE_WEATHER_WARNING.format(deg=grid_deg, km=round(grid_deg * KM_PER_DEGREE)))

    # Step 3: checkpoint weather. RateLimited / UpstreamError go up (core logic).
    series_by_point = series_for(lattice)

    # Step 4: risk per checkpoint, segment miles and route stats.
    route_outputs = []
    for route, checkpoints in zip(labelled, all_checkpoints):
        seg = segment_miles([cp["mile"] for cp in checkpoints])  # from UNROUNDED miles
        cp_outputs = []
        for cp, seg_mi in zip(checkpoints, seg):
            series = series_by_point.get(snap(cp["lat"], cp["lon"], grid_deg))
            cp_outputs.append(_checkpoint_output(cp, seg_mi, series, load_lb))
        stats = route_stats([cp["risk"] for cp in cp_outputs], seg)

        duration_s = int(route["travel_time_s"])  # driving time; the ranking uses it
        rest_s = round(rest_seconds(duration_s))  # rest breaks on the way
        # The last checkpoint sits at the end of the route, so the distance is its mile.
        # (sample_checkpoints always returns at least one checkpoint.)
        distance_mi = checkpoints[-1]["mile"]
        route_outputs.append(
            {
                "id": route["id"],
                "label": route["label"],
                "source": route["source"],
                "via": route["via"],
                "rank": None,  # set by rank_routes below
                "recommended": False,
                "distance_mi": round_half_up(distance_mi, DISTANCE_DECIMALS),
                "duration_s": duration_s,
                "departure_iso": iso_utc(departure),
                "rest_s": rest_s,
                "arrival_iso": iso_utc(departure + timedelta(seconds=duration_s + rest_s)),
                "geometry": _geometry(route["points"]),
                "stats": stats,
                "checkpoints": cp_outputs,
            }
        )
    logger.info(
        "Plan: %d routes, %d checkpoint weather points, checkpoints done in %.2f s",
        len(route_outputs), len(lattice), time.monotonic() - started,
    )

    # Step 5: ranking and recommendation. route_outputs keeps the id order.
    ranked = rank_routes(route_outputs)
    best = ranked[0]
    runner_up = ranked[1] if len(ranked) > 1 else None
    recommendation = {
        "route_id": best["id"],
        "status": recommendation_status(best["stats"]),
        "reason": recommendation_reason(best, runner_up),
    }

    # Step 6: heatmap (a failure here never fails the plan).
    started = time.monotonic()
    heatmap_json = _build_heatmap(
        labelled, series_by_point, series_for, now_utc, load_lb, departure, all_warnings
    )
    logger.info("Plan: heatmap done in %.2f s", time.monotonic() - started)

    # Step 7: the response.
    synthetic = bool(req.get("synthetic_weather", False))
    default_source = WEATHER_SYNTHETIC if synthetic else WEATHER_FROM_SERVER
    return {
        "request": {
            "origin": _place(req["origin"]),
            "destination": _place(req["destination"]),
            "departure_iso": iso_utc(departure),
            "depart_now": bool(req["depart_now"]),
            "load_lb": load_lb,
            "interval_miles": interval_miles,
            "vehicle_weight_kg": req["vehicle_weight_kg"],
            "assumed_tare_kg": req["assumed_tare_kg"],
        },
        "generated_at": iso_utc(now_utc),
        "synthetic_weather": synthetic,
        "weather_source": req.get("weather_source", default_source),
        "recommendation": recommendation,
        "warnings": all_warnings,
        "routes": route_outputs,
        "heatmap": heatmap_json,
    }


def _place(place: dict) -> dict:
    return {"label": place["label"], "lat": place["lat"], "lon": place["lon"]}


# ---------------------------------------------------------------------------
# Browser weather fallback
# ---------------------------------------------------------------------------

# The browser downloads 1 hour more before and 2 hours more after the hours we
# need. Why: the browser sends the plan again a few seconds later, so "now"
# (the heatmap start, or the departure for "depart now") can move into the next hour.
WINDOW_MARGIN_BEFORE_S = 1 * SECONDS_PER_HOUR
WINDOW_MARGIN_AFTER_S = 2 * SECONDS_PER_HOUR
BROWSER_POINT_DECIMALS = 4  # same as geo.SNAP_DECIMALS: lattice and cell points have 4 decimals
WEATHER_VARIABLES = ("wind", "gust", "rain", "showers", "snow")


def _ceil_to_hour(unix: int) -> int:
    """Unix seconds rounded up to the full hour."""
    return -(-int(unix) // SECONDS_PER_HOUR) * SECONDS_PER_HOUR


def _unix_from_iso(text: str) -> int:
    """Turn "2026-12-01T14:00:00Z" into unix seconds."""
    moment = datetime.strptime(text, ISO_UTC_FORMAT).replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


def _record_points_dry_run(req: dict, routes: list[dict], now_utc: datetime) -> tuple[list[Point], dict]:
    """Run assemble_plan once without weather, and record every point it asks for.

    The recording series_for returns {} (no data for any point), so nothing
    raises and the heatmap keeps its finest cells. Returns (the unique points
    in the order they were asked: checkpoint points first, then the heatmap
    cells; the plan JSON of this dry run).
    """
    asked: list[Point] = []

    def recording_series_for(points: list[Point]) -> dict[Point, dict]:
        asked.extend(points)
        return {}

    dry_plan = assemble_plan(req, routes, recording_series_for, now_utc)
    return unique_points(asked), dry_plan


def weather_hours_window(dry_plan: dict, departure: datetime, now_utc: datetime) -> tuple[int, int]:
    """Return (start_unix, hours): the forecast hours that the plan looks up.

    From the earliest to the latest moment we need (the 49 heatmap hours and
    every checkpoint ETA), plus the margins above, and kept inside the hours
    that Open-Meteo returns (yesterday 00:00 UTC + 264 hours).
    """
    departure_unix = _whole_second(departure).timestamp()
    heatmap_start, _starts_at = heatmap.window_start(now_utc.timestamp(), departure_unix)
    first = heatmap_start
    last = heatmap_start + (heatmap.HOURS - 1) * SECONDS_PER_HOUR

    # The second request runs a little later. For a departure 49-50 hours ahead,
    # the heatmap can then start "now" instead of at the departure (48 hours
    # earlier). So we also cover the heatmap start of a "now" one hour later.
    # (Its end is already covered by the margin after.)
    later = now_utc + timedelta(seconds=WINDOW_MARGIN_BEFORE_S)
    later_start, _starts_at = heatmap.window_start(later.timestamp(), departure_unix)
    first = min(first, later_start)

    for route in dry_plan["routes"]:
        for cp in route["checkpoints"]:
            eta = _unix_from_iso(cp["eta_iso"])
            first = min(first, eta)
            last = max(last, eta)

    start = heatmap.floor_to_hour(first) - WINDOW_MARGIN_BEFORE_S
    end = _ceil_to_hour(last) + WINDOW_MARGIN_AFTER_S

    # The same hours as weather.get_series: from yesterday 00:00 UTC, 264 hours.
    now_unix = int(now_utc.timestamp())
    today_start = now_unix - now_unix % weather.SECONDS_PER_DAY
    series_start = today_start - weather.PAST_DAYS * weather.SECONDS_PER_DAY
    series_end = series_start + weather.SERIES_HOURS * SECONDS_PER_HOUR
    start = max(start, series_start)
    end = min(end, series_end)
    if end <= start:  # cannot happen for a valid departure; keep at least one hour
        end = start + SECONDS_PER_HOUR
    return start, (end - start) // SECONDS_PER_HOUR


def weather_request_for(req: dict, routes: list[dict], now_utc: datetime) -> dict:
    """The "weather_request" of a WEATHER_NEEDED answer: what the browser must download.

    {"points": [[lat, lon], ...], "start_unix": ..., "hours": ...,
     "open_meteo": {"url": ..., "params": ..., "chunk_size": 100}}
    The server still decides everything (points, hours, risk). The browser only
    downloads the raw forecast, with the same request the server would make.
    May raise PlanValidationError (too many weather points), like assemble_plan.
    """
    points, dry_plan = _record_points_dry_run(req, routes, now_utc)
    start_unix, hours = weather_hours_window(dry_plan, req["departure_utc"], now_utc)
    return {
        "points": [[lat, lon] for lat, lon in points],
        "start_unix": start_unix,
        "hours": hours,
        "open_meteo": {
            "url": weather.FORECAST_URL,
            "params": dict(weather.QUERY_PARAMS),
            "chunk_size": weather.CHUNK_SIZE,
        },
    }


def _point_key(lat: float, lon: float) -> Point:
    """The dictionary key of a weather point: (lat, lon) rounded to 4 decimals."""
    return (round(lat, BROWSER_POINT_DECIMALS), round(lon, BROWSER_POINT_DECIMALS))


def browser_series_for(weather_payload: dict) -> SeriesFor:
    """A series_for(points) function that reads the weather the browser sent.

    weather_payload is the validated "weather" field of the plan request:
    {"start_unix", "hours", "points", "wind", "gust", "rain", "showers", "snow"}.
    A point the browser did not send is simply missing from the answer, so its
    checkpoints and cells show "No data" (never Low). Nothing is cached.
    """
    start_unix = weather_payload["start_unix"]
    times = [start_unix + i * SECONDS_PER_HOUR for i in range(weather_payload["hours"])]

    series_by_key: dict[Point, dict] = {}
    for index, (lat, lon) in enumerate(weather_payload["points"]):
        series = {"times": times}
        for name in WEATHER_VARIABLES:
            series[name] = weather_payload[name][index]
        series_by_key[_point_key(lat, lon)] = series

    def series_for(points: list[Point]) -> dict[Point, dict]:
        result: dict[Point, dict] = {}
        for point in points:
            series = series_by_key.get(_point_key(point[0], point[1]))
            if series is not None:
                result[point] = series
        return result

    return series_for


# ---------------------------------------------------------------------------
# build_plan (network)
# ---------------------------------------------------------------------------


def vehicle_weight_kg(load_lb: int, tare_kg: int) -> int:
    """Total truck weight for TomTom: tare + load converted to kg, rounded."""
    return round(tare_kg + load_lb * LB_TO_KG)


def build_plan(validated: dict) -> dict:
    """Route with TomTom (+ via-waypoint fallback), then assemble the plan with real weather.

    validated is PlanRequestSerializer.validated_data. May raise NoRoute,
    RateLimited, UpstreamError, PlanValidationError or WeatherNeeded.

    Where the weather comes from (settings.WEATHER_SOURCE):
    - FAKE_WEATHER=true: synthetic weather, always.
    - The request has "weather" (and the mode is not "server"): the browser's weather.
    - "browser" mode, or "auto" while the server is blocked: WeatherNeeded at once.
    - Otherwise the server downloads it. In "auto" mode a RateLimited or
      UpstreamError of the checkpoint weather becomes WeatherNeeded, and so
      does a plan without a heatmap because Open-Meteo blocked the server
      (429) while it fetched the heatmap cells.
    """
    now = datetime.now(timezone.utc)
    tare_kg = settings.ASSUMED_TARE_KG
    weight_kg = vehicle_weight_kg(validated["load_lb"], tare_kg)
    origin = (validated["origin"]["lat"], validated["origin"]["lon"])
    dest = (validated["destination"]["lat"], validated["destination"]["lon"])
    departure = validated["departure_utc"]
    depart_now = validated["depart_now"]
    if depart_now:
        # Use the same "now" as the heatmap start, so the departure is always hour 0.
        departure = now.replace(microsecond=0)

    started = time.monotonic()
    primary = tomtom.calculate_routes(origin, dest, departure, depart_now, weight_kg)
    routes = alternatives.ensure_three(primary, origin, dest, departure, depart_now, weight_kg)
    logger.info("Plan: routing done in %.2f s (%d routes)", time.monotonic() - started, len(routes))

    req = {
        "origin": validated["origin"],
        "destination": validated["destination"],
        "departure_utc": departure,
        "depart_now": depart_now,
        "load_lb": validated["load_lb"],
        "interval_miles": validated["interval_miles"],
        "vehicle_weight_kg": weight_kg,
        "assumed_tare_kg": tare_kg,
        "synthetic_weather": settings.FAKE_WEATHER,
    }
    mode = settings.WEATHER_SOURCE
    browser_weather = validated.get("weather")

    if settings.FAKE_WEATHER:
        req["weather_source"] = WEATHER_SYNTHETIC
        series_for = weather.get_series  # it returns synthetic series
    elif browser_weather is not None and mode != "server":
        req["weather_source"] = WEATHER_FROM_BROWSER
        series_for = browser_series_for(browser_weather)
    elif mode == "browser" or (mode == "auto" and weather.server_blocked()):
        raise _weather_needed(req, routes, now)
    else:
        req["weather_source"] = WEATHER_FROM_SERVER
        series_for = weather.get_series

    started = time.monotonic()
    try:
        plan = assemble_plan(req, routes, series_for, now)
    except (RateLimited, UpstreamError):
        # Only the checkpoint weather can raise these here (the heatmap catches its own).
        if mode == "auto" and req["weather_source"] == WEATHER_FROM_SERVER:
            raise _weather_needed(req, routes, now) from None
        raise

    # The checkpoint weather worked (for example from the cache), but Open-Meteo
    # refused the heatmap cells (429), so the plan has no heatmap. In "auto" mode
    # the browser can download all of it instead, so the user gets a full plan.
    if (
        mode == "auto"
        and req["weather_source"] == WEATHER_FROM_SERVER
        and plan["heatmap"] is None
        and weather.server_blocked()
    ):
        raise _weather_needed(req, routes, now)
    logger.info("Plan: weather, risk and heatmap done in %.2f s", time.monotonic() - started)
    return plan


def _weather_needed(req: dict, routes: list[dict], now: datetime) -> WeatherNeeded:
    """The WeatherNeeded error that asks the browser to download the forecast."""
    weather_request = weather_request_for(req, routes, now)
    logger.info(
        "Plan: asking the browser for the weather (%d points, %d hours)",
        len(weather_request["points"]), weather_request["hours"],
    )
    return WeatherNeeded(weather_request)
