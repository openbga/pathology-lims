from django.urls import path

from . import views

app_name = "stain_runs"
urlpatterns = [
    path("", views.run_list, name="runs"),
    path("new/", views.start, name="start"),
    path("repeat/", views.repeat, name="repeat"),
    path("<int:pk>/", views.workspace, name="workspace"),
    path("<int:pk>/end/", views.end, name="end"),
    path("<int:pk>/abandon/", views.abandon, name="abandon"),
]
