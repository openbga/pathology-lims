from django.urls import path

from . import views

app_name = "intraoperative"

urlpatterns = [
    path("", views.history, name="history"),
    path("receive/", views.action_page, {"action": "receive"}, name="receive"),
    path("<int:entry_id>/correct/", views.action_page, {"action": "correct"}, name="correct"),
    path("<int:entry_id>/result/", views.action_page, {"action": "result"}, name="result"),
    path("<int:entry_id>/void/", views.action_page, {"action": "void"}, name="void"),
    path("<int:entry_id>/correlate/", views.action_page, {"action": "correlate"}, name="correlate"),
]
