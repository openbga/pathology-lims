from django.urls import path, re_path

from . import delivery_queue, views

app_name = "reports"

# A version is addressed by its number only (reports.models.NUMBER_PATTERN).
VERSION = r"(?P<number>[A-Z]{1,3}[0-9]{2}-[0-9]{6,}-R[1-9][0-9]*)"

urlpatterns = [
    path("undelivered/", delivery_queue.undelivered, name="undelivered"),
    path("cases/<int:pk>/sign/", views.sign, name="sign"),
    re_path(rf"^{VERSION}/$", views.version, name="version"),
    re_path(rf"^{VERSION}/pdf/$", views.download, name="download"),
]
