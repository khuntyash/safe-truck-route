"""Small time helpers. Pure Python, no Django."""

from datetime import datetime, timezone

ISO_UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
SECONDS_PER_HOUR = 3600


def iso_utc(moment: datetime) -> str:
    """ISO 8601 in UTC with Z and no microseconds, e.g. 2026-12-01T14:00:00Z.

    moment must be timezone-aware (a naive datetime would be read as local time).
    """
    return moment.astimezone(timezone.utc).strftime(ISO_UTC_FORMAT)


def iso_utc_from_unix(unix_s: int | float) -> str:
    """Unix seconds as ISO 8601 in UTC with Z, e.g. 2026-12-01T14:00:00Z."""
    return iso_utc(datetime.fromtimestamp(unix_s, tz=timezone.utc))
