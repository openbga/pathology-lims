from django.urls import path

from . import gynecology_views, primary_views, views
from .queues import screening_queue

app_name = "cytology"
case_path = "cases/<int:pk>/"
part_path = case_path + "parts/<int:part_pk>/"
preparation_path = case_path + "preparations/<slug:kind>/<int:material_pk>/"

urlpatterns = [
    path("screening/", screening_queue, name="screening"),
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
