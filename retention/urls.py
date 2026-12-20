from django.urls import path

from . import views

app_name = "retention"
urlpatterns = [
    path("", views.rules, name="rules"),
    path("rules/new/", views.rule_create, name="rule-create"),
    path("rules/<int:pk>/edit/", views.rule_edit, name="rule-edit"),
    path("cases/<int:case_id>/hold/", views.hold_place, name="hold-place"),
    path("cases/<int:case_id>/hold/release/", views.hold_release, name="hold-release"),
]
