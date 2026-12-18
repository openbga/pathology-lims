from django.urls import path

from . import (
    correlation_views,
    gynecology_views,
    primary_views,
    rescreen_views,
    statistics_views,
    views,
    workload_views,
)
from .queues import screening_queue
from .rescreen_list_views import rescreening_queue

app_name = "cytology"
case_path = "cases/<int:pk>/"
part_path = case_path + "parts/<int:part_pk>/"
preparation_path = case_path + "preparations/<slug:kind>/<int:material_pk>/"

urlpatterns = [
    path("screening/", screening_queue, name="screening"),
    path("rescreening/", rescreening_queue, name="rescreening"),
    path("rescreening/policy/", rescreen_views.rescreen_policy, name="rescreen-policy"),
    path("rescreening/<int:pk>/", rescreen_views.rescreen_page, name="rescreen"),
    path(
        "rescreening/<int:pk>/<slug:action>/",
        rescreen_views.rescreen_action,
        name="rescreen-action",
    ),
    path("correlation/", correlation_views.correlation_queue, name="correlation"),
    path(
        "correlation/<int:trigger_id>/",
        correlation_views.correlation_trigger,
        name="correlation-trigger",
    ),
    path(
        "correlation/<int:trigger_id>/<int:peer_id>/",
        correlation_views.correlation_review,
        name="correlation-review",
    ),
    path(
        "correlation/<int:trigger_id>/<int:peer_id>/record/",
        correlation_views.correlation_action,
        name="correlation-action",
    ),
    path("statistics/", statistics_views.statistics_page, name="statistics"),
    path("statistics/download/", statistics_views.statistics_csv, name="statistics-csv"),
    path("workload/", workload_views.workload, name="workload"),
    path("workload/declare/", workload_views.workload_declaration, name="workload-declaration"),
    path("workload/people/<int:user_id>/", workload_views.workload_person, name="workload-person"),
    path("workload/limits/", workload_views.workload_limits, name="workload-limits"),
    path(
        "workload/limits/<int:user_id>/",
        workload_views.workload_assessment,
        name="workload-assessment",
    ),
    path("workload/policy/", workload_views.workload_policy, name="workload-policy"),
    path("gynecology/<int:pk>/", primary_views.gynecology_page, name="gynecology"),
    path(
        "gynecology/<int:pk>/<slug:action>/",
        primary_views.gynecology_action,
        name="gynecology-action",
    ),
    path(case_path, views.case_page, name="case"),
    path(
        case_path + "gynecology-history/",
        gynecology_views.history_editor,
        name="gynecology-history",
    ),
    path(part_path, views.part_page, name="part"),
    path(part_path + "details/", views.part_record, name="part-record"),
    path(part_path + "direct/", views.direct, name="direct"),
    path(part_path + "cell-block/", views.cell_block, name="cell-block"),
    path(preparation_path, views.preparation_page, name="preparation"),
    path(preparation_path + "<slug:action>/", views.screening_action, name="screening-action"),
]
