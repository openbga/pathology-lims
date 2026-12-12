from django.urls import path

from . import views

app_name = "processing"
urlpatterns = [
    path("", views.run_list, name="runs"),
    path("new/", views.start, name="start"),
    path("<int:pk>/", views.workspace, name="workspace"),
    path("<int:pk>/end/", views.end, name="end"),
    path("cases/<int:case_id>/blocks/<int:block_id>/embed/", views.embed, name="embed"),
]
