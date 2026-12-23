from django.urls import path

from . import views

app_name = "portal_orders"
urlpatterns = [
    path("", views.order_list, name="list"),
    path("<str:number>/", views.order_detail, name="detail"),
    path("<str:number>/requisition/", views.requisition, name="requisition"),
]
