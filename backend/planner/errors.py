"""App exceptions and the DRF exception handler.

Every API error has the same JSON shape:
    {"error": {"code": "...", "message": "...", "retry_after_s": 40, "field": "..."}}
("retry_after_s" and "field" only when they apply.)
"""

import logging
import math

from django.http import Http404
from rest_framework import exceptions as drf_exceptions
from rest_framework.response import Response

logger = logging.getLogger(__name__)


class PlannerError(Exception):
    """Base class for errors we raise on purpose."""

    code = "INTERNAL"
    status = 500

    def __init__(self, message: str, retry_after_s: int | None = None, field: str | None = None):
        super().__init__(message)
        self.message = message
        self.retry_after_s = retry_after_s
        self.field = field


class PlanValidationError(PlannerError):
    """Bad input that we can only detect inside the plan logic (for example too many points)."""

    code = "VALIDATION_ERROR"
    status = 400


class NoRoute(PlannerError):
    code = "NO_ROUTE"
    status = 422


class RateLimited(PlannerError):
    """An upstream API or our own weather budget is busy. Always has retry_after_s."""

    code = "RATE_LIMITED"
    status = 503

    def __init__(self, message: str, retry_after_s: int = 30, field: str | None = None):
        super().__init__(message, retry_after_s=max(1, int(retry_after_s)), field=field)


class UpstreamError(PlannerError):
    code = "UPSTREAM_ERROR"
    status = 502


def _error_response(status: int, code: str, message: str, retry_after_s=None, field=None) -> Response:
    body = {"code": code, "message": message}
    if retry_after_s is not None:
        body["retry_after_s"] = int(retry_after_s)
    if field:
        body["field"] = field
    response = Response({"error": body}, status=status)
    if retry_after_s is not None:
        response["Retry-After"] = str(int(retry_after_s))
    return response


def _first_validation_error(detail, prefix: str = "") -> tuple[str | None, str]:
    """Return (field path, message) of the first error in a DRF error detail."""
    if isinstance(detail, dict):
        for key, value in detail.items():
            name = key if not prefix else f"{prefix}.{key}"
            if key == "non_field_errors":
                name = prefix or None
            return _first_validation_error(value, name or "")
    if isinstance(detail, list) and detail:
        return _first_validation_error(detail[0], prefix)
    return (prefix or None), str(detail)


def exception_handler(exc, context):
    """Turn any exception into the standard error JSON. Never leak a stack trace."""
    if isinstance(exc, drf_exceptions.Throttled):
        wait = max(1, math.ceil(exc.wait or 1))
        view = context.get("view")
        what = "plans" if getattr(view, "throttle_scope", "") == "plan" else "requests"
        return _error_response(
            429, "RATE_LIMITED", f"Too many {what} from your network. Try again in {wait} s.", retry_after_s=wait
        )

    if isinstance(exc, drf_exceptions.ValidationError):
        field, message = _first_validation_error(exc.detail)
        return _error_response(400, "VALIDATION_ERROR", message, field=field)

    if isinstance(exc, PlannerError):
        return _error_response(exc.status, exc.code, exc.message, exc.retry_after_s, exc.field)

    if isinstance(exc, (Http404, drf_exceptions.NotFound)):
        return _error_response(404, "NOT_FOUND", "Not found.")

    if isinstance(exc, drf_exceptions.ParseError):
        return _error_response(400, "VALIDATION_ERROR", "The request body is not valid JSON.")

    if isinstance(exc, drf_exceptions.APIException):
        return _error_response(exc.status_code, "BAD_REQUEST", str(exc.detail))

    # Anything else is a bug. Log it on the server (the key filter applies),
    # and return a plain JSON 500, even when DEBUG is True.
    logger.error("Unhandled error in API view", exc_info=exc)
    return _error_response(500, "INTERNAL", "Something went wrong.")
