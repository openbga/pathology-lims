from django.urls import path

from . import lot_views, views

app_name = "stain_runs"
urlpatterns = [
    path("", views.run_list, name="runs"),
    path("new/", views.start, name="start"),
    path("repeat/", views.repeat, name="repeat"),
    path("lots/", lot_views.lots_list, name="lots"),
    path("lots/<int:pk>/", lot_views.lot, name="lot"),
    path("<int:pk>/lots/new/", lot_views.record, name="lot-record"),
    path("<int:pk>/lots/<int:lot_pk>/correct/", lot_views.correct, name="lot-correct"),
    path("<int:pk>/lots/<int:lot_pk>/remove/", lot_views.remove, name="lot-remove"),
    path("<int:pk>/", views.workspace, name="workspace"),
    path("<int:pk>/end/", views.end, name="end"),
    path("<int:pk>/abandon/", views.abandon, name="abandon"),
]
