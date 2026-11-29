from django.urls import include, path, re_path

from planner.views import spa_index

urlpatterns = [
    path("api/", include("planner.urls")),
    # Everything that is not an API or static path returns the React app.
    # Registered last so it never hides the API routes.
    re_path(r"^(?!api/|static/).*$", spa_index),
]
