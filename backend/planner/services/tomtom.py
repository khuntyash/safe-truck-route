"""TomTom client: route parsing, truck routing and geocoding.

Key safety:
- TomTom only accepts the key as the ?key= query parameter, so every request
  URL contains the key. The requests library puts that URL into some exception
  texts. So we never call raise_for_status(), we never log a URL, and we turn
  every requests exception into our own UpstreamError with a fixed message.
"""

import hashlib
import logging
import math
import time
from datetime import datetime, timezone
from urllib.parse import quote

import requests
from django.conf import settings
from django.core.cache import cache

from planner.errors import NoRoute, RateLimited, UpstreamError
from planner.services.timeutil import iso_utc

logger = logging.getLogger(__name__)

ROUTING_URL = "https://api.tomtom.com/routing/1/calculateRoute/{locations}/json"
GEOCODE_URL = "https://api.tomtom.com/search/2/geocode/{query}.json"

TIMEOUT_S = 20
BACKOFF_S = (1, 2, 4)  # waits between attempts after HTTP 429, so 4 attempts in total
RATE_LIMIT_RETRY_AFTER_S = 30

ROUTE_CACHE_TTL_S = 3600  # 1 hour
GEOCODE_CACHE_TTL_S = 24 * 3600  # 24 hours
GEOCODE_LIMIT = 5  # place search is worldwide: TomTom truck routing and Open-Meteo cover other countries too

NO_ROUTE_CODE = "NO_ROUTE_FOUND"
NO_ROUTE_MESSAGE = "No truck route found between these places."
ROUTING_UNAVAILABLE = "Routing service unavailable."
GEOCODING_UNAVAILABLE = "Geocoding service unavailable."
NETWORK_ERROR = "TomTom request failed (timeout or network error)"

# Our own daily cap on TomTom calls (the free tier allows 2,500 a day). Without
# it, one visitor could use up the day's quota and break the demo for everyone.
DAILY_CALL_LIMIT = 2000
SECONDS_PER_DAY = 86400
DAILY_LIMIT_MESSAGE = "The free daily routing limit of this demo is used up. Try again in {seconds} s."

# One shared session: it reuses the TCP/TLS connection between calls.
# gunicorn threads share it. That is fine here: its connection pool is
# thread-safe, and the only shared state that is not (the cookie jar) is never
# used, because TomTom sets no cookies.
_session = requests.Session()


# ---------------------------------------------------------------------------
# Parsing (pure, no network)
# ---------------------------------------------------------------------------


def _to_utc_iso(text: str) -> str:
    """Turn TomTom's local time with offset (2026-12-01T08:00:00-06:00) into UTC with Z."""
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return iso_utc(moment)


def _leg_points(leg: dict) -> list[tuple[float, float]]:
    """Read the (lat, lon) points of one leg."""
    points = []
    for point in leg.get("points") or []:
        points.append((float(point["latitude"]), float(point["longitude"])))
    return points


def _parse_progress(route_json: dict) -> list[dict]:
    """Read the progress array. distanceInMeters is optional; entries without a time are skipped."""
    progress = []
    for item in route_json.get("progress") or []:
        if "pointIndex" not in item or item.get("travelTimeInSeconds") is None:
            continue
        entry = {
            "pointIndex": int(item["pointIndex"]),
            "travelTimeInSeconds": item["travelTimeInSeconds"],
        }
        if item.get("distanceInMeters") is not None:
            entry["distanceInMeters"] = item["distanceInMeters"]
        progress.append(entry)
    progress.sort(key=lambda entry: entry["pointIndex"])
    return progress


def parse_route(route_json: dict) -> dict:
    """Turn one TomTom route into our route dict.

    Legs are joined into one point list. TomTom may or may not repeat the
    joining point at the start of the next leg, and progress[].pointIndex
    counts one of the two lists. So we build both lists and keep the one whose
    last index matches the last progress pointIndex. Without progress we keep
    the list without repeated points.
    """
    try:
        summary = route_json["summary"]
        length_m = float(summary["lengthInMeters"])
        travel_time_s = int(summary["travelTimeInSeconds"])
        departure_iso = _to_utc_iso(summary["departureTime"])
        arrival_iso = _to_utc_iso(summary["arrivalTime"])

        concatenated: list[tuple[float, float]] = []
        deduplicated: list[tuple[float, float]] = []
        for leg in route_json.get("legs") or []:
            points = _leg_points(leg)
            concatenated.extend(points)
            if deduplicated and points and points[0] == deduplicated[-1]:
                deduplicated.extend(points[1:])
            else:
                deduplicated.extend(points)

        progress = _parse_progress(route_json)
    except (KeyError, TypeError, ValueError):
        raise UpstreamError("Routing service returned an unexpected response.") from None

    if len(deduplicated) < 2:
        raise UpstreamError("Routing service returned a route without enough points.")

    points = deduplicated
    if progress:
        last_index = progress[-1]["pointIndex"]
        if last_index == len(deduplicated) - 1:
            points = deduplicated
        elif last_index == len(concatenated) - 1:
            points = concatenated
        else:
            logger.warning(
                "TomTom progress does not match the route points (last pointIndex %s, %s points)",
                last_index,
                len(deduplicated),
            )
            # Keep only entries that point inside our list, so later code cannot index past the end.
            progress = [entry for entry in progress if entry["pointIndex"] < len(points)]

    return {
        "points": points,
        "progress": progress,
        "length_m": length_m,
        "travel_time_s": travel_time_s,
        "departure_iso": departure_iso,
        "arrival_iso": arrival_iso,
    }


def parse_response(response_json: dict) -> list[dict]:
    """Parse every route in a calculateRoute response (TomTom order is kept)."""
    routes = []
    for route_json in response_json.get("routes") or []:
        routes.append(parse_route(route_json))
    return routes


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


def _api_key(not_configured_message: str) -> str:
    key = settings.TOMTOM_API_KEY
    if not key:
        raise UpstreamError(not_configured_message)
    return key


def count_daily_call() -> None:
    """Count one TomTom call for today (UTC). Raises RateLimited when the day's cap is reached.

    Like the weather budget, the counter is in the shared cache and is not
    perfectly atomic across workers; for a demo that is fine.
    """
    now = time.time()
    key = f"tomtom:calls:{int(now // SECONDS_PER_DAY)}"
    seconds_left = max(1, math.ceil(SECONDS_PER_DAY - now % SECONDS_PER_DAY))
    used = cache.get(key, 0)
    if used >= DAILY_CALL_LIMIT:
        logger.warning("TomTom daily cap of %s calls reached", DAILY_CALL_LIMIT)
        raise RateLimited(DAILY_LIMIT_MESSAGE.format(seconds=seconds_left), retry_after_s=seconds_left)
    cache.set(key, used + 1, timeout=seconds_left)


def _get(url: str, params, busy_message: str) -> requests.Response:
    """GET with a retry on HTTP 429 (wait 1, 2, 4 s). Never leaks the URL.

    Every attempt counts against our daily cap (count_daily_call).
    """
    for attempt in range(len(BACKOFF_S) + 1):
        count_daily_call()
        try:
            response = _session.get(url, params=params, timeout=TIMEOUT_S)
        except requests.RequestException:
            # The original exception text may contain the URL with the key, so we drop it.
            logger.warning("TomTom request failed (timeout or network error)")
            raise UpstreamError(NETWORK_ERROR) from None
        if response.status_code != 429:
            return response
        if attempt < len(BACKOFF_S):
            time.sleep(BACKOFF_S[attempt])
    logger.warning("TomTom kept answering HTTP 429")
    raise RateLimited(busy_message, retry_after_s=RATE_LIMIT_RETRY_AFTER_S)


def _json_or_none(response: requests.Response):
    try:
        return response.json()
    except ValueError:
        return None


def _error_texts(body) -> list[str]:
    """Collect the error code and message strings from a TomTom error body.

    TomTom uses two shapes:
      {"error": {"description": "... NO_ROUTE_FOUND ..."}}            (formatVersion 0.0.12)
      {"detailedError": {"code": "NO_ROUTE_FOUND", "message": "..."}} (newer)
    """
    texts = []
    if not isinstance(body, dict):
        return texts
    for name in ("error", "detailedError"):
        part = body.get(name)
        if isinstance(part, str):
            texts.append(part)
        elif isinstance(part, dict):
            for field in ("code", "description", "message"):
                if isinstance(part.get(field), str):
                    texts.append(part[field])
            for detail in part.get("details") or []:
                if isinstance(detail, dict) and isinstance(detail.get("code"), str):
                    texts.append(detail["code"])
    return texts


def _is_no_route(body) -> bool:
    for text in _error_texts(body):
        if NO_ROUTE_CODE in text:
            return True
    return False


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------


def _format_point(point: tuple[float, float]) -> str:
    return f"{point[0]:.6f},{point[1]:.6f}"


def format_depart_at(departure_utc: datetime, depart_now: bool) -> str:
    """departAt value: the word "now", or RFC 3339 in UTC like 2026-12-01T14:00:00+00:00."""
    if depart_now:
        return "now"
    if departure_utc.tzinfo is None:
        departure_utc = departure_utc.replace(tzinfo=timezone.utc)
    return departure_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def route_cache_key(
    origin: tuple[float, float],
    dest: tuple[float, float],
    departure_utc: datetime,
    depart_now: bool,
    vehicle_weight_kg: int,
    via: tuple[float, float] | None,
    max_alternatives: int,
) -> str:
    """route:{olat}:{olon}:{dlat}:{dlon}:{departure hour or now:hour}:{kg}, plus via and alternatives."""
    if depart_now:
        hour = "now:" + datetime.now(timezone.utc).strftime("%Y%m%d%H")
    else:
        if departure_utc.tzinfo is None:
            departure_utc = departure_utc.replace(tzinfo=timezone.utc)
        hour = departure_utc.astimezone(timezone.utc).strftime("%Y%m%d%H")
    via_part = "direct" if via is None else f"via{via[0]:.3f},{via[1]:.3f}"
    return (
        f"route:{origin[0]:.3f}:{origin[1]:.3f}:{dest[0]:.3f}:{dest[1]:.3f}:"
        f"{hour}:{vehicle_weight_kg}:{via_part}:alt{max_alternatives}"
    )


def build_route_params(
    key: str, departure_utc: datetime, depart_now: bool, vehicle_weight_kg: int, max_alternatives: int
) -> list[tuple[str, str]]:
    """Query parameters as a list of pairs, so extendedRouteRepresentation can appear twice."""
    params = [("key", key), ("maxAlternatives", str(max_alternatives))]
    if max_alternatives > 0:
        params.append(("alternativeType", "anyRoute"))
    params += [
        ("travelMode", "truck"),
        ("vehicleCommercial", "true"),
        ("vehicleWeight", str(int(vehicle_weight_kg))),
        ("routeType", "fastest"),
        ("departAt", format_depart_at(departure_utc, depart_now)),
        ("routeRepresentation", "polyline"),
        ("extendedRouteRepresentation", "distance"),
        ("extendedRouteRepresentation", "travelTime"),
    ]
    return params


def calculate_routes(
    origin: tuple[float, float],
    dest: tuple[float, float],
    departure_utc: datetime,
    depart_now: bool,
    vehicle_weight_kg: int,
    via: tuple[float, float] | None = None,
    max_alternatives: int = 2,
) -> list[dict]:
    """Ask TomTom for truck routes (fastest first, then alternatives). Cached for 1 hour."""
    key = _api_key("Routing is not configured on the server.")

    cache_key = route_cache_key(origin, dest, departure_utc, depart_now, vehicle_weight_kg, via, max_alternatives)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    stops = [origin] if via is None else [origin, via]
    stops.append(dest)
    locations = ":".join(_format_point(stop) for stop in stops)
    url = ROUTING_URL.format(locations=locations)
    params = build_route_params(key, departure_utc, depart_now, vehicle_weight_kg, max_alternatives)

    response = _get(url, params, "Routing service busy, try again shortly.")
    status = response.status_code
    body = _json_or_none(response)

    if status == 200:
        if not isinstance(body, dict):
            raise UpstreamError("Routing service returned an unexpected response.")
        routes = parse_response(body)
        if not routes:
            raise NoRoute(NO_ROUTE_MESSAGE)
        cache.set(cache_key, routes, ROUTE_CACHE_TTL_S)
        return routes

    if status == 400 and _is_no_route(body):
        raise NoRoute(NO_ROUTE_MESSAGE)

    logger.warning("TomTom routing failed with HTTP %s", status)
    if status == 400:
        raise UpstreamError("Routing service rejected the request.")
    raise UpstreamError(ROUTING_UNAVAILABLE)


# ---------------------------------------------------------------------------
# Geocoding
# ---------------------------------------------------------------------------


def geocode_cache_key(query: str) -> str:
    """geo:<sha256 of the lowercased query>.

    We hash the text because a cache key must not contain spaces or special
    characters (memcached rule; Django warns about it on every backend).
    """
    normalized = query.strip().lower()
    return "geo:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _result_label(result: dict) -> str:
    address = result.get("address") or {}
    label = address.get("freeformAddress")
    if label:
        return label
    parts = []
    for field in ("municipality", "countrySubdivision"):
        if address.get(field):
            parts.append(address[field])
    return ", ".join(parts)


def parse_geocode(body: dict) -> list[dict]:
    """Turn a TomTom geocode response into [{label, lat, lon}].

    TomTom can return the same place twice (for example "Denver, CO" as a city
    and as a geography), so a label we already have is skipped.
    """
    places = []
    seen_labels = set()
    for result in body.get("results") or []:
        position = result.get("position") or {}
        if position.get("lat") is None or position.get("lon") is None:
            continue
        label = _result_label(result)
        if not label or label in seen_labels:
            continue
        seen_labels.add(label)
        places.append({"label": label, "lat": float(position["lat"]), "lon": float(position["lon"])})
    return places


def geocode(query: str) -> list[dict]:
    """Find up to 5 US places for a free-text query. Cached for 24 hours."""
    text = query.strip()
    if not text:
        return []

    key = _api_key("Geocoding is not configured on the server.")

    cache_key = geocode_cache_key(text)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    url = GEOCODE_URL.format(query=quote(text, safe=""))
    params = [("key", key), ("limit", str(GEOCODE_LIMIT))]

    response = _get(url, params, "Geocoding service busy, try again shortly.")
    body = _json_or_none(response)
    if response.status_code != 200 or not isinstance(body, dict):
        logger.warning("TomTom geocoding failed with HTTP %s", response.status_code)
        raise UpstreamError(GEOCODING_UNAVAILABLE)

    places = parse_geocode(body)
    cache.set(cache_key, places, GEOCODE_CACHE_TTL_S)
    return places
