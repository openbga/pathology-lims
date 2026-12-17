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
    path("<int:pk>/correct/", views.case_correct, name="correct"),
    path("<int:pk>/parts/<int:part_pk>/correct/", views.part_correct, name="correct-part"),
    path("<int:pk>/cancel/", views.case_cancel, name="cancel"),
    path("<int:pk>/move/", views.case_move, name="move"),
]
