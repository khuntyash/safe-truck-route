"""Input validation for the plan endpoint (POST /api/plan/)."""

import math
from datetime import datetime, timedelta, timezone

from rest_framework import serializers

from planner.services.geo import haversine_m
from planner.services.plan import INTERVAL_CHOICES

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


class PlanRequestSerializer(serializers.Serializer):
    """POST /api/plan/ body.

    validated_data is a plain dict:
        origin, destination ({label, lat, lon}), departure_utc (aware UTC datetime),
        depart_now (bool), load_lb (int), interval_miles (int).
    If the departure is at or before now + 2 minutes, depart_now is True and
    departure_utc is the server's current time.
    """

    origin = PlaceSerializer()
    destination = PlaceSerializer()
    departure_iso = serializers.CharField(max_length=64)
    load_lb = serializers.IntegerField(min_value=MIN_LOAD_LB, max_value=MAX_LOAD_LB)
    interval_miles = serializers.IntegerField()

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
        }
