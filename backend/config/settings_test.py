"""Settings for pytest: in-memory cache, fake key, no network weather."""

import os

os.environ.setdefault("SECRET_KEY", "test-only-secret-key")

from .settings import *  # noqa: E402,F401,F403

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "tests",
    }
}
TOMTOM_API_KEY = "test-key-not-real"
FAKE_WEATHER = False
# Fixed here, so a WEATHER_SOURCE line in the local .env never changes the tests.
WEATHER_SOURCE = "auto"
