from django.urls import path

from . import views

app_name = "external_systems"
urlpatterns = [
    path("", views.system_list, name="list"),
    path("new/", views.system_form, name="create"),
    path("<int:pk>/edit/", views.system_form, name="edit"),
    path("cases/<int:case_pk>/slide-images/", views.case_images, name="images"),
    path("cases/<int:case_pk>/slides/<int:slide_pk>/image/", views.image_add, name="image-add"),
    path(
        "cases/<int:case_pk>/slide-images/<int:image_pk>/remove/",
        views.image_remove,
        name="image-remove",
    ),
    path("cases/<int:case_pk>/identifiers/", views.identifiers, name="identifiers"),
    path("cases/<int:case_pk>/identifiers/new/", views.identifier_add, name="identifier-add"),
    path(
        "cases/<int:case_pk>/identifiers/<int:identifier_pk>/remove/",
        views.identifier_remove,
        name="identifier-remove",
    ),
]
