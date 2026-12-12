from django.urls import path

from . import views

app_name = "stations"
urlpatterns = [
    path("", views.scan, name="scan"),
    path(
        "<int:case_id>/<slug:station>/<slug:kind>/<int:item_id>/",
        views.check,
        name="check",
    ),
]
