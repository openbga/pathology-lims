from django.urls import path

from . import views

app_name = "patients"

urlpatterns = [
    path("", views.patient_list, name="list"),
    path("find/", views.patient_find, name="find"),
    path("new/", views.patient_create, name="create"),
    path("duplicates/", views.patient_duplicates, name="duplicates"),
    path("merge/", views.patient_merge, name="merge"),
    path("merges/", views.patient_merges, name="merges"),
    path("<int:pk>/", views.patient_detail, name="detail"),
    path("<int:pk>/correct/", views.patient_edit, name="edit"),
    path("<int:pk>/status/", views.patient_status, name="status"),
    path("<int:pk>/reveal/<slug:detail>/", views.patient_reveal, name="reveal"),
    path("<int:pk>/identifiers/new/", views.identifier_add, name="identifier-add"),
    path("identifiers/<int:pk>/reveal/", views.identifier_reveal, name="identifier-reveal"),
    path("identifiers/<int:pk>/status/", views.identifier_status, name="identifier-status"),
    path("identifiers/<int:pk>/correct/", views.identifier_correct, name="identifier-correct"),
    path(
        "corrections/<int:pk>/reveal/<slug:detail>/",
        views.correction_reveal,
        name="correction-reveal",
    ),
]
