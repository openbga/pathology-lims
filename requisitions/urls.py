from django.urls import path

from . import queue_views, views

app_name = "requisitions"
CASE = "<int:pk>/requisition/"
urlpatterns = [
    path("deficiencies/", queue_views.deficiencies, name="deficiencies"),
    path("deficiencies/holds/", queue_views.held_cases, name="holds"),
    path("oral-requests/", queue_views.oral_requests, name="oral-requests"),
    path(CASE + "deficiencies/new/", views.action_page, {"action": "raise"}, name="raise"),
    path(
        CASE + "deficiencies/<int:target_id>/contact/",
        views.action_page,
        {"action": "contact"},
        name="contact",
    ),
    path(
        CASE + "deficiencies/<int:target_id>/decide/",
        views.action_page,
        {"action": "decide"},
        name="decide",
    ),
    path(CASE + "oral/new/", views.action_page, {"action": "oral"}, name="oral"),
    path(
        CASE + "oral/<int:target_id>/solicit/",
        views.action_page,
        {"action": "solicit"},
        name="solicit",
    ),
    path(
        CASE + "oral/<int:target_id>/authorize/",
        views.action_page,
        {"action": "authorize"},
        name="authorize",
    ),
    path(
        CASE + "oral/<int:target_id>/files/<int:file_pk>/withdraw/",
        views.withdraw_authorization,
        name="authorization-withdraw",
    ),
]
