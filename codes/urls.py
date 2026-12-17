from django.urls import path

from . import views

app_name = "codes"
urlpatterns = [
    path("", views.system_list, name="system-list"),
    path("new/", views.system_create, name="system-create"),
    path("<int:pk>/", views.system_detail, name="system-detail"),
    path("<int:pk>/edit/", views.system_edit, name="system-edit"),
    path("<int:pk>/load/", views.concept_load, name="concept-load"),
    path("<int:pk>/concepts/", views.concept_list, name="concept-list"),
]
