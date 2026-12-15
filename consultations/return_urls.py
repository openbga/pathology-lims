from django.urls import path

from . import return_views as views

app_name = "consultation_returns"

urlpatterns = [
    path("", views.inventory, name="inventory"),
    path("record/", views.select, name="select"),
    path("review/", views.review, name="review"),
    path("<int:batch_id>/correct/", views.change, name="correct"),
    path("<int:batch_id>/void/", views.change, {"void": True}, name="void"),
]
