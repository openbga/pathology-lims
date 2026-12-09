from django.urls import path

from . import views

app_name = "cases"
urlpatterns = [
    path("", views.case_list, name="list"),
    path("new/", views.case_new, name="new"),
    path("<int:pk>/", views.case_detail, name="detail"),
    path("<int:pk>/files/", views.case_files, name="files"),
    path("<int:pk>/age/", views.collection_age, name="collection-age"),
    path("<int:pk>/parts/<int:part_pk>/label/", views.container_label, name="container-label"),
]
