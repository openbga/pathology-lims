from django.urls import path

from . import views

app_name = "custody"

item = "cases/<int:case_id>/<slug:kind>/<int:item_id>/"
urlpatterns = [
    path(item, views.history, name="history"),
    path(item + "handover/", views.record_handling, name="handover"),
    path(item + "correct/", views.record_handling, {"correction": True}, name="correct"),
    path("locations/", views.location_list, name="location-list"),
    path("locations/new/", views.location_form, name="location-create"),
    path("locations/<int:pk>/edit/", views.location_form, name="location-edit"),
]
