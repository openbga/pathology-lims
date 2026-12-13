from django.urls import path

from . import directory_views as directory

app_name = "referrals"

urlpatterns = [
    path("laboratories/", directory.laboratory_list, name="laboratory-list"),
    path("laboratories/new/", directory.laboratory_form, name="laboratory-create"),
    path("laboratories/<int:pk>/", directory.laboratory_detail, name="laboratory-detail"),
    path("laboratories/<int:pk>/edit/", directory.laboratory_form, name="laboratory-edit"),
]
