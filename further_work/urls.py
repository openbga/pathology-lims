from django.urls import include, path

from . import views
from .actions import ACTIONS

app_name = "further_work"

urlpatterns = [
    path("cases/<int:case_id>/order/", views.order, name="order"),
    path(
        "cases/<int:case_id>/order/panel/<int:panel_revision_id>/",
        views.order_panel,
        name="order-panel",
    ),
    path("cases/<int:case_id>/orders/<int:order_id>/", views.detail, name="detail"),
]

urlpatterns += [
    path(
        f"cases/<int:case_id>/orders/<int:order_id>/{action}/",
        views.order_action,
        {"action": action},
        name=action,
    )
    for action in ACTIONS
]

urlpatterns += [path("", include("further_work.queue_urls"))]
