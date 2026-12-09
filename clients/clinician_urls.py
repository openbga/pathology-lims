from django.urls import path

from . import clinician_views as views

app_name = "clinicians"
urlpatterns = [
    path("", views.clinician_list, name="list"),
    path("new/", views.clinician_create, name="create"),
    path("<int:pk>/", views.clinician_detail, name="detail"),
    path("<int:pk>/edit/", views.clinician_edit, name="edit"),
    path("<int:pk>/identifiers/new/", views.identifier_add, name="identifier-add"),
    path(
        "<int:pk>/identifiers/<int:identifier_pk>/",
        views.identifier_edit,
        name="identifier-edit",
    ),
    path("<int:pk>/organizations/new/", views.affiliation_add, name="affiliation-add"),
    path(
        "<int:pk>/organizations/<int:affiliation_pk>/",
        views.affiliation_edit,
        name="affiliation-edit",
    ),
    path("identifier-schemes/", views.scheme_list, name="scheme-list"),
    path("identifier-schemes/new/", views.scheme_create, name="scheme-create"),
    path("identifier-schemes/<int:pk>/", views.scheme_edit, name="scheme-edit"),
]
