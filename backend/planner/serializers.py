"""Input validation for the plan endpoint (POST /api/plan/)."""

import math
from datetime import datetime, timedelta, timezone

from rest_framework import serializers

from planner.services.geo import haversine_m
from planner.services.plan import INTERVAL_CHOICES, WEATHER_VARIABLES
from planner.services.timeutil import SECONDS_PER_HOUR
from planner.services.weather import SERIES_HOURS

LABEL_MAX_LENGTH = 200
MIN_LOAD_LB = 1
MAX_LOAD_LB = 80_000
MIN_TRIP_M = 1000.0  # origin and destination at least 1 km apart

PAST_LIMIT = timedelta(hours=1)  # departures up to 1 hour ago are accepted ...
DEPART_NOW_WINDOW = timedelta(minutes=2)  # ... and anything up to now + 2 min means "depart now"
FUTURE_LIMIT = timedelta(days=7)  # the weather forecast covers about 7 days + the trip

DEPARTURE_RANGE_MESSAGE = "Pick a time between now and 7 days ahead (weather forecast limit)."
DEPARTURE_FORMAT_MESSAGE = "Enter the departure as an ISO 8601 time, for example 2026-12-01T14:00:00Z."
DEPARTURE_TIMEZONE_MESSAGE = "Add a time zone to the departure, for example 2026-12-01T14:00:00Z."
INTERVAL_MESSAGE = "Choose 10, 25 or 50 miles."
TOO_CLOSE_MESSAGE = "Origin and destination must be at least 1 km apart."
NOT_A_NUMBER_MESSAGE = "Enter a real number."

# The optional "weather" field: the forecast that the browser downloaded after
# a 409 WEATHER_NEEDED answer (see services/plan.py browser_series_for()).
WEATHER_START_PAST_LIMIT = timedelta(days=2)
# A trip can start 7 days ahead, and then the hours start at the departure.
# So the first hour may be up to the end of the 10-day forecast.
WEATHER_START_FUTURE_LIMIT = timedelta(days=10)
WEATHER_MAX_HOURS = SERIES_HOURS  # 264, everything Open-Meteo returns
WEATHER_MAX_POINTS = 1000
WEATHER_MAX_VALUE = 500  # mph or inches; real values are far below this
WEATHER_BAD_MESSAGE = "The weather data from the browser is not valid: {problem}."


def utc_now() -> datetime:
    """The server's current time in UTC (a function, so tests can replace it)."""
    return datetime.now(timezone.utc)


class PlaceSerializer(serializers.Serializer):
    """A place picked from the geocode list: {label, lat, lon}."""

    label = serializers.CharField(min_length=1, max_length=LABEL_MAX_LENGTH)
    lat = serializers.FloatField(min_value=-90, max_value=90)
    lon = serializers.FloatField(min_value=-180, max_value=180)

    def validate(self, attrs):
        # FloatField accepts the text "nan", and NaN passes every min/max check.
        for name in ("lat", "lon"):
            if not math.isfinite(attrs[name]):
                raise serializers.ValidationError({name: NOT_A_NUMBER_MESSAGE})
        return attrs


def _is_number(value) -> bool:
    """True for an int or a finite float. (In Python True and False are ints too, so we refuse them.)

    An int is always finite. We do not call math.isfinite() on it: a huge JSON
    integer (400 digits) cannot become a float and would raise OverflowError.
    The range checks after this refuse such a number.
    """
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _weather_error(problem: str) -> serializers.ValidationError:
    return serializers.ValidationError(WEATHER_BAD_MESSAGE.format(problem=problem))


def _check_weather_points(points) -> list[tuple[float, float]]:
    """Check "points": a list of 1..1000 [lat, lon] pairs. Returns (lat, lon) tuples."""
    if not isinstance(points, list) or not 1 <= len(points) <= WEATHER_MAX_POINTS:
        raise _weather_error(f"points must be a list of 1 to {WEATHER_MAX_POINTS} [lat, lon] pairs")
    result = []
    for point in points:
        if not isinstance(point, list) or len(point) != 2:
            raise _weather_error("every point must be [lat, lon]")
        lat, lon = point
        if not _is_number(lat) or not _is_number(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180:
            raise _weather_error("a point is outside the map")
        result.append((lat, lon))
    return result


def _check_weather_rows(name: str, rows, point_count: int, hours: int) -> None:
    """Check one variable: one list per point, each with `hours` values (null or 0..500)."""
    if not isinstance(rows, list) or len(rows) != point_count:
        raise _weather_error(f"{name} must have one list per point")
    for row in rows:
        if not isinstance(row, list) or len(row) != hours:
            raise _weather_error(f"every {name} list must have {hours} values")
        for value in row:
            if value is None:
                continue
            if not _is_number(value) or not 0 <= value <= WEATHER_MAX_VALUE:
                raise _weather_error(f"{name} values must be null or numbers from 0 to {WEATHER_MAX_VALUE}")


class PlanRequestSerializer(serializers.Serializer):
    """POST /api/plan/ body.

    validated_data is a plain dict:
        origin, destination ({label, lat, lon}), departure_utc (aware UTC datetime),
        depart_now (bool), load_lb (int), interval_miles (int), weather (dict or None).
    If the departure is at or before now + 2 minutes, depart_now is True and
    departure_utc is the server's current time.
    "weather" is only sent by the browser after a 409 WEATHER_NEEDED answer:
        {"start_unix", "hours", "points": [[lat, lon], ...],
         "wind", "gust", "rain", "showers", "snow": [[one value per hour] per point]}
    """

    origin = PlaceSerializer()
    destination = PlaceSerializer()
    departure_iso = serializers.CharField(max_length=64)
    load_lb = serializers.IntegerField(min_value=MIN_LOAD_LB, max_value=MAX_LOAD_LB)
    interval_miles = serializers.IntegerField()
    weather = serializers.JSONField(required=False)

    def validate_departure_iso(self, value: str) -> datetime:
        """Parse the ISO text (a trailing Z is fine) into an aware UTC datetime.

        The conversion to UTC is inside the try too: a date at the very edge of
        the calendar with an offset (0001-01-01T00:00:00+01:00) cannot move to
        UTC and raises OverflowError. That is bad input, so it is a 400.
        """
        try:
            moment = datetime.fromisoformat(value.strip())
            if moment.tzinfo is None:
                raise serializers.ValidationError(DEPARTURE_TIMEZONE_MESSAGE)
            return moment.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            raise serializers.ValidationError(DEPARTURE_FORMAT_MESSAGE) from None

    def validate_interval_miles(self, value: int) -> int:
        if value not in INTERVAL_CHOICES:
            raise serializers.ValidationError(INTERVAL_MESSAGE)
        return value

    def validate_weather(self, value) -> dict:
        """Check the browser's forecast: sizes, hours and values."""
        if not isinstance(value, dict):
            raise _weather_error("it must be an object")

        start_unix = value.get("start_unix")
        if not isinstance(start_unix, int) or isinstance(start_unix, bool) or start_unix % SECONDS_PER_HOUR != 0:
            raise _weather_error("start_unix must be a whole hour in unix seconds")
        now = utc_now()
        earliest = int((now - WEATHER_START_PAST_LIMIT).timestamp())
        latest = int((now + WEATHER_START_FUTURE_LIMIT).timestamp())
        if not earliest <= start_unix <= latest:
            raise _weather_error("start_unix is too far from now")

        hours = value.get("hours")
        if not isinstance(hours, int) or isinstance(hours, bool) or not 1 <= hours <= WEATHER_MAX_HOURS:
            raise _weather_error(f"hours must be a whole number from 1 to {WEATHER_MAX_HOURS}")

        points = _check_weather_points(value.get("points"))
        result = {"start_unix": start_unix, "hours": hours, "points": points}
        for name in WEATHER_VARIABLES:
            rows = value.get(name)
            _check_weather_rows(name, rows, len(points), hours)
            result[name] = rows
        return result

    def validate(self, attrs):
        now = utc_now().replace(microsecond=0)
        departure = attrs["departure_iso"]
        if departure < now - PAST_LIMIT or departure > now + FUTURE_LIMIT:
            raise serializers.ValidationError({"departure_iso": DEPARTURE_RANGE_MESSAGE})

        depart_now = departure <= now + DEPART_NOW_WINDOW
        if depart_now:
            departure = now

        origin = dict(attrs["origin"])
        destination = dict(attrs["destination"])
        distance = haversine_m((origin["lat"], origin["lon"]), (destination["lat"], destination["lon"]))
        if distance < MIN_TRIP_M:
            raise serializers.ValidationError({"destination": TOO_CLOSE_MESSAGE})

        return {
            "origin": origin,
            "destination": destination,
            "departure_utc": departure,
            "depart_now": depart_now,
            "load_lb": attrs["load_lb"],
            "interval_miles": attrs["interval_miles"],
            "weather": attrs.get("weather"),
        }
