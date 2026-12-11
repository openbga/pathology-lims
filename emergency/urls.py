from django.urls import path

from . import views

app_name = "emergency"
urlpatterns = [
    path("", views.use_list, name="list"),
    path("<int:pk>/", views.use_detail, name="use"),
    path("<int:pk>/end/", views.end, name="end"),
    path("cases/<int:case_pk>/", views.start, name="start"),
    path("settings/", views.settings_edit, name="settings"),
]
