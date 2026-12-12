from django.urls import path

from . import views

app_name = "snippets"
urlpatterns = [
    path("", views.snippet_list, name="list"),
    path("new/", views.snippet_create, name="create"),
    path("<int:pk>/", views.snippet_detail, name="detail"),
    path("<int:pk>/edit/", views.snippet_edit, name="edit"),
    path("<int:pk>/retire/", views.snippet_retire, name="retire"),
]
