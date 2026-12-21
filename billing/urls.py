from django.urls import path

from . import views

app_name = "billing"
urlpatterns = [
    path("cases/<int:case_id>/", views.details, name="details"),
]
