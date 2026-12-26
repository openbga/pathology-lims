from django.urls import path

from . import views

app_name = "clinical"
urlpatterns = [
    path("cases/<int:pk>/specimens/<int:part_pk>/order/", views.order, name="order"),
    path("cases/<int:pk>/orders/<int:order_pk>/cancel/", views.cancel, name="cancel"),
]
