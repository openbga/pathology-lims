from django.urls import path, re_path

from . import views
from .models import NUMBER_ROUTE

app_name = "portal_orders"
urlpatterns = [
    path("", views.order_list, name="list"),
    re_path(rf"^{NUMBER_ROUTE}/$", views.order_detail, name="detail"),
    re_path(rf"^{NUMBER_ROUTE}/requisition/$", views.requisition, name="requisition"),
    re_path(rf"^{NUMBER_ROUTE}/accession/$", views.accession, name="accession"),
]
