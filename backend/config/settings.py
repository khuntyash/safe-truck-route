"""Django settings for the Safe Truck Route Planner.

Values come from environment variables. Locally they are read from the
repo-root .env file. On Render they are set in the dashboard / render.yaml.
"""

import os
import re
from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent  # backend/
REPO_DIR = BASE_DIR.parent  # repo root

env = environ.Env()
env_file = REPO_DIR / ".env"
if env_file.exists():
    env.read_env(str(env_file))

DEBUG = env.bool("DEBUG", default=False)

SECRET_KEY = env("SECRET_KEY", default="")
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = "dev-only-insecure-key"
    else:
        raise ImproperlyConfigured("SECRET_KEY must be set when DEBUG is False.")

ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])
CSRF_TRUSTED_ORIGINS = []
RENDER_EXTERNAL_HOSTNAME = os.environ.get("RENDER_EXTERNAL_HOSTNAME")
if RENDER_EXTERNAL_HOSTNAME:
    ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)
    CSRF_TRUSTED_ORIGINS = [f"https://{RENDER_EXTERNAL_HOSTNAME}"]

# Render terminates TLS in front of the app. Do NOT redirect to HTTPS here,
# because Render's health check may use plain HTTP (check --deploy warning W008).
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# Tell browsers to use HTTPS for one hour. Only sent on HTTPS requests, so the
# local http:// server is not affected. No includeSubDomains or preload
# (warnings W005 and W021): the app lives on a host name we do not own.
SECURE_HSTS_SECONDS = 0 if DEBUG else 3600
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.staticfiles",
    "rest_framework",
    "planner",
]

# No CsrfViewMiddleware (check --deploy warning W003): the API has no cookies,
# sessions or logins, so there is nothing a cross-site request could misuse.
# GZipMiddleware compresses the API answers (a plan is about 320 KB of JSON,
# about 60 KB gzipped). They hold no secrets, so the BREACH attack does not
# apply. WhiteNoise serves its own pre-compressed static files.
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.gzip.GZipMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
# These deploy-check warnings are explained in the comments above, so we silence them.
SILENCED_SYSTEM_CHECKS = ["security.W003", "security.W005", "security.W008", "security.W021"]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
    },
]

# The app stores nothing in a database. SQLite is only here because
# django.contrib.auth (used by DRF) expects a database to be configured.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True

# Static files: WhiteNoise serves the built React app (frontend/dist) at /static/.
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
FRONTEND_DIST = REPO_DIR / "frontend" / "dist"
STATICFILES_DIRS = [FRONTEND_DIST] if FRONTEND_DIST.exists() else []
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}
# Vite puts a content hash in every built JS and CSS file name
# (assets/index-BISNI7tn.js), so such a file never changes. WhiteNoise can then
# tell the browser to keep it for a year ("immutable"). Other files (for
# example index.html) keep the short default cache time.
HASHED_ASSET_URL = re.compile(r"^/static/assets/.+-[A-Za-z0-9_-]{8,}\.(js|css)$")


def is_hashed_asset(path: str, url: str) -> bool:
    return HASHED_ASSET_URL.match(url) is not None


WHITENOISE_IMMUTABLE_FILE_TEST = is_hashed_asset

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# One file-based cache, shared by all gunicorn workers on the same machine.
_cache_dir = Path(env("CACHE_DIR", default=str(REPO_DIR / ".cache")))
if not _cache_dir.is_absolute():
    _cache_dir = REPO_DIR / _cache_dir
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": str(_cache_dir),
        "TIMEOUT": 3600,
        "OPTIONS": {"MAX_ENTRIES": 20000},
    }
}

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    # SafeJSONParser: very deeply nested JSON is a 400, not a 500 (planner/parsers.py).
    # The other two are DRF's default form parsers.
    "DEFAULT_PARSER_CLASSES": [
        "planner.parsers.SafeJSONParser",
        "rest_framework.parsers.FormParser",
        "rest_framework.parsers.MultiPartParser",
    ],
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.ScopedRateThrottle"],
    # Place search waits 400 ms after the last key press, so 30 per minute is plenty
    # for a person and keeps one visitor from using up the TomTom quota.
    # A plan can cost 2 requests (WEATHER_NEEDED, then the same plan with the
    # browser's weather), so 10 plans per minute means about 5 real plans.
    "DEFAULT_THROTTLE_RATES": {"plan": "10/min", "geocode": "30/min"},
    "NUM_PROXIES": 1,
    "EXCEPTION_HANDLER": "planner.errors.exception_handler",
}

# App settings
TOMTOM_API_KEY = env("TOMTOM_API_KEY", default="")
ASSUMED_TARE_KG = env.int("ASSUMED_TARE_KG", default=15000)
FAKE_WEATHER = env.bool("FAKE_WEATHER", default=False)

# Who downloads the Open-Meteo forecast (FAKE_WEATHER=true always wins):
# - "server":  only the server. Open-Meteo errors become 503 / 502 errors.
# - "auto":    the server first. When Open-Meteo refuses (for example the daily
#              limit of a shared hosting IP), the API answers 409 WEATHER_NEEDED
#              and the visitor's browser downloads the forecast instead.
# - "browser": always the browser (the server never calls Open-Meteo).
WEATHER_SOURCE_CHOICES = ("server", "auto", "browser")
WEATHER_SOURCE = env("WEATHER_SOURCE", default="auto").strip().lower()
if WEATHER_SOURCE not in WEATHER_SOURCE_CHOICES:
    raise ImproperlyConfigured("WEATHER_SOURCE must be server, auto or browser.")

# The largest request body Django accepts. The default is 2.5 MB. A plan with
# the browser's weather usually needs 51 hours, a few hundred KB (Dallas-Denver).
# The most is a departure 47-50 hours ahead (about 100 hours); a very long trip
# then reaches about 2-3 MB. So 6 MB leaves room. A bigger body gets HTTP 413.
DATA_UPLOAD_MAX_MEMORY_SIZE = 6 * 1024 * 1024

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "redact_key": {"()": "planner.log_filters.RedactKeyFilter"},
    },
    "formatters": {
        "simple": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
            # The filter sits on the HANDLER, so it also cleans records that
            # propagate up from urllib3, requests and Django.
            "filters": ["redact_key"],
        },
    },
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {
        # Django adds its own handlers to the "django" logger (a console handler
        # when DEBUG=True, and mail_admins). They have no key filter, so a record
        # would be printed once unredacted. Here we replace them with our
        # filtered console handler only, and stop the record from going up to
        # the root logger too (that would print it twice).
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
