from django.urls import path, re_path

from . import views

urlpatterns = [
    path("health/", views.health, name="health"),
    path("geocode/", views.GeocodeView.as_view(), name="geocode"),
    path("plan/", views.PlanView.as_view(), name="plan"),
    # Last: any other /api/ path gets the JSON 404 {"error": {...}}, never an
    # HTML page. It also catches "plan" without the slash, so Django does not
    # try to redirect a POST (which fails with an HTML debug page when DEBUG=True).
    re_path(r"^.*$", views.api_not_found, name="api-not-found"),
]
