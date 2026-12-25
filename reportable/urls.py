from django.urls import path

from . import views

app_name = "reportable"
urlpatterns = [
    path("", views.queue, name="queue"),
    path("<int:pk>/", views.entry, name="entry"),
    path("<int:pk>/reported/", views.reported, name="reported"),
    path("<int:pk>/not-reportable/", views.not_reportable, name="not-reportable"),
    path("<int:pk>/return/", views.returned, name="return"),
    path("lists/", views.lists, name="lists"),
    path("lists/new/", views.list_form, name="list-create"),
    path("lists/<int:pk>/", views.list_rules, name="list"),
    path("lists/<int:pk>/edit/", views.list_form, name="list-edit"),
    path("lists/<int:pk>/rules/new/", views.rules_add, name="rules-add"),
    path("rules/<int:pk>/retire/", views.rule_retire, name="rule-retire"),
]
