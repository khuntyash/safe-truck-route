"""API views.

/api/health/   wake-up ping, never throttled.
/api/geocode/  place search for the trip form (30 per minute per IP).
/api/plan/     the full trip plan (10 per minute per IP; a plan whose weather the
               browser downloads costs 2 requests: 409 WEATHER_NEEDED, then the plan).

Errors are turned into {"error": {...}} JSON by planner.errors.exception_handler.
"""

from pathlib import Path

from django.conf import settings
from django.http import HttpResponse
from rest_framework import serializers
from rest_framework.decorators import api_view, throttle_classes
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from planner.serializers import PlanRequestSerializer
from planner.services import plan, tomtom

MIN_QUERY_LENGTH = 3
MAX_QUERY_LENGTH = 200


@api_view(["GET"])
@throttle_classes([])
def health(request):
    return Response({"ok": True})


@api_view(["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
@throttle_classes([])
def api_not_found(request):
    """Any unknown /api/ path: a JSON 404 in the standard error shape."""
    raise NotFound()


class GeocodeView(APIView):
    """GET /api/geocode/?q=Dallas -> {"results": [{"label", "lat", "lon"}]}."""

    throttle_scope = "geocode"  # ScopedRateThrottle is the default throttle class

    def get(self, request):
        query = request.query_params.get("q", "").strip()
        if len(query) < MIN_QUERY_LENGTH:
            raise serializers.ValidationError({"q": f"Type at least {MIN_QUERY_LENGTH} characters."})
        if len(query) > MAX_QUERY_LENGTH:
            raise serializers.ValidationError({"q": f"Type at most {MAX_QUERY_LENGTH} characters."})
        return Response({"results": tomtom.geocode(query)})


class PlanView(APIView):
    """POST /api/plan/ -> the plan JSON (see services/plan.py and frontend/src/types.ts)."""

    throttle_scope = "plan"

    def post(self, request):
        serializer = PlanRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(plan.build_plan(serializer.validated_data))


FRONTEND_NOT_BUILT = (
    "Frontend not built. Run `npm run build` in frontend/, then `python manage.py collectstatic --no-input`."
)


def spa_index(request):
    """Serve the built React app's index.html for every non-API path.

    With DEBUG off, WhiteNoise serves the JS and CSS files from STATIC_ROOT (the
    collectstatic copy), so we read index.html from there too. Then the page
    always names asset files that really exist, even after a local rebuild of
    frontend/dist without collectstatic. With DEBUG on (runserver), WhiteNoise
    serves frontend/dist directly, so we read index.html from there.
    """
    folder = Path(settings.FRONTEND_DIST) if settings.DEBUG else Path(settings.STATIC_ROOT)
    index_file = folder / "index.html"
    if not index_file.exists():
        return HttpResponse(FRONTEND_NOT_BUILT, content_type="text/plain", status=503)
    return HttpResponse(index_file.read_bytes(), content_type="text/html; charset=utf-8")
