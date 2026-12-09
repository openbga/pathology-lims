from django.urls import path

from . import microtomy_views, views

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
    path("cases/<int:pk>/slides/cut/", microtomy_views.cut_case, name="cut-case"),
    path("cases/<int:pk>/blocks/<int:block_pk>/slides/", microtomy_views.cut_block, name="cut"),
    path(
        "cases/<int:pk>/parts/<int:part_pk>/preparations/",
        microtomy_views.prepare_part,
        name="prepare",
    ),
]
