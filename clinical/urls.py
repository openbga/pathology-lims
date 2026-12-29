from django.urls import path

from . import views

app_name = "clinical"
urlpatterns = [
    path("to-perform/", views.work, name="work"),
    path("to-review/", views.to_review, name="to-review"),
    path("cases/<int:pk>/specimens/<int:part_pk>/order/", views.order, name="order"),
    path("cases/<int:pk>/orders/<int:order_pk>/cancel/", views.cancel, name="cancel"),
    path("cases/<int:pk>/orders/<int:order_pk>/result/", views.result, name="result"),
    path("cases/<int:pk>/orders/<int:order_pk>/review/", views.review, name="review"),
    path("cases/<int:pk>/orders/<int:order_pk>/return/", views.send_back, name="return"),
    path("cases/<int:pk>/orders/<int:order_pk>/confirm/", views.confirm, name="confirm"),
]
