from django.urls import path

from . import views

app_name = "archive"
urlpatterns = [
    path("", views.boxes, name="boxes"),
    path("find/", views.find, name="find"),
    path("boxes/new/", views.box_create, name="box-create"),
    path("boxes/<int:pk>/", views.box, name="box"),
    path("boxes/<int:pk>/move/", views.box_move, name="box-move"),
    path("boxes/<int:pk>/items/<int:filing_id>/remove/", views.remove, name="remove"),
]
