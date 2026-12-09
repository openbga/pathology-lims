"""The Scheduled jobs page, at /lab/scheduled-jobs/. Admin only."""

from django.urls import path

from . import views

app_name = "jobs"
urlpatterns = [
    path("", views.overview, name="overview"),
]
