from django.urls import path, re_path

from . import views
from .models import NUMBER_ROUTE

app_name = "portal_orders"
urlpatterns = [
    path("", views.order_list, name="list"),
    re_path(rf"^{NUMBER_ROUTE}/$", views.order_detail, name="detail"),
    re_path(rf"^{NUMBER_ROUTE}/requisition/$", views.requisition, name="requisition"),
    re_path(rf"^{NUMBER_ROUTE}/accession/$", views.accession, name="accession"),
    re_path(rf"^{NUMBER_ROUTE}/link/$", views.link, name="link"),
    re_path(rf"^{NUMBER_ROUTE}/unlink/$", views.unlink, name="unlink"),
    re_path(rf"^{NUMBER_ROUTE}/close/$", views.close, name="close"),
    re_path(rf"^{NUMBER_ROUTE}/reopen/$", views.reopen, name="reopen"),
]
