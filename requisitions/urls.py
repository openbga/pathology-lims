from django.urls import path

from . import views

app_name = "requisitions"
urlpatterns = [
    path("deficiencies/new/", views.action_page, {"action": "raise"}, name="raise"),
    path(
        "deficiencies/<int:target_id>/contact/",
        views.action_page,
        {"action": "contact"},
        name="contact",
    ),
    path(
        "deficiencies/<int:target_id>/decide/",
        views.action_page,
        {"action": "decide"},
        name="decide",
    ),
    path("oral/new/", views.action_page, {"action": "oral"}, name="oral"),
    path("oral/<int:target_id>/solicit/", views.action_page, {"action": "solicit"}, name="solicit"),
    path(
        "oral/<int:target_id>/authorize/",
        views.action_page,
        {"action": "authorize"},
        name="authorize",
    ),
    path(
        "oral/<int:target_id>/files/<int:file_pk>/withdraw/",
        views.withdraw_authorization,
        name="authorization-withdraw",
    ),
]
