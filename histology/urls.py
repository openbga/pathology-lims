from django.urls import path

from . import gynecology_views, microtomy_views, rejected_views, staining_views, views

app_name = "histology"
urlpatterns = [
    path("grossing/", views.queue, name="queue"),
    path("cases/<int:pk>/", views.case_grossing, name="case"),
    path("cases/<int:pk>/parts/<int:part_pk>/gross/", views.gross, name="gross"),
    path("cases/<int:pk>/parts/<int:part_pk>/blocks/", views.blocks, name="blocks"),
    path("cases/<int:pk>/parts/<int:part_pk>/correct/", views.correct, name="correct"),
    path("cases/<int:pk>/parts/<int:part_pk>/photographs/", views.photographs, name="photographs"),
    path("cases/<int:pk>/blocks/<int:block_pk>/withdraw/", views.withdraw, name="withdraw"),
    path("microtomy/", microtomy_views.queue, name="microtomy"),
    path("cases/<int:pk>/slides/", microtomy_views.case_slides_page, name="slides"),
    path(
        "cases/<int:pk>/parts/<int:part_pk>/gynecologic-slide/",
        gynecology_views.record_slide,
        name="gynecology-slide",
    ),
    path("cases/<int:pk>/slides/cut/", microtomy_views.cut_case, name="cut-case"),
    path("cases/<int:pk>/blocks/<int:block_pk>/slides/", microtomy_views.cut_block, name="cut"),
    path(
        "cases/<int:pk>/parts/<int:part_pk>/preparations/",
        microtomy_views.prepare_part,
        name="prepare",
    ),
    path(
        "cases/<int:pk>/slides/<int:slide_pk>/cut-again/",
        staining_views.cut_again_slide,
        name="cut-again",
    ),
    path("staining/", staining_views.queue, name="staining"),
    path("rejected/", rejected_views.rejected_list, name="rejected"),
    path("cases/<int:pk>/staining/", staining_views.case_page, name="staining-case"),
    path("cases/<int:pk>/staining/stained/", staining_views.stained, name="stained"),
    path("cases/<int:pk>/staining/checked/", staining_views.checked, name="checked"),
    path("cases/<int:pk>/staining/scan/", staining_views.scan, name="scan"),
    path("cases/<int:pk>/slides/<int:slide_pk>/reject/", staining_views.reject, name="reject"),
    path("cases/<int:pk>/send-back/", staining_views.send_back_case, name="send-back"),
    path("cases/<int:pk>/ready-again/", staining_views.ready_again, name="ready-again"),
]
