from django.urls import path, re_path

from . import addendum_views, amendment_views, delivery_queue, delivery_views, views

app_name = "reports"

# A version is addressed by its number only (reports.models.NUMBER_PATTERN).
VERSION = r"(?P<number>[A-Z]{1,3}[0-9]{2}-[0-9]{6,}-R[1-9][0-9]*)"
DESTINATION = rf"{VERSION}/delivery/(?P<destination_id>[0-9]+)"

urlpatterns = [
    path("undelivered/", delivery_queue.undelivered, name="undelivered"),
    path("cases/<int:pk>/sign/", views.sign, name="sign"),
    path("cases/<int:pk>/copies/", delivery_views.copies, name="copies"),
    path("cases/<int:pk>/copies/add/", delivery_views.copy_add, name="copy_add"),
    path(
        "cases/<int:pk>/copies/<int:recipient_id>/withdraw/",
        delivery_views.copy_withdraw,
        name="copy_withdraw",
    ),
    re_path(rf"^{VERSION}/$", views.version, name="version"),
    re_path(rf"^{VERSION}/addendum/$", addendum_views.add_addendum, name="add_addendum"),
    re_path(rf"^{VERSION}/amend/$", amendment_views.amend, name="amend"),
    re_path(rf"^{VERSION}/pdf/$", views.download, name="download"),
    re_path(rf"^{VERSION}/delivery/$", delivery_views.delivery, name="delivery"),
    re_path(rf"^{DESTINATION}/record/$", delivery_views.delivery_record, name="delivery_record"),
    re_path(rf"^{DESTINATION}/void/$", delivery_views.delivery_void, name="delivery_void"),
]
