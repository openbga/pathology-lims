from django.urls import path

from . import views

app_name = "labels"
urlpatterns = [
    path("layouts/", views.layout_list, name="layout-list"),
    path("layouts/<slug:kind>/", views.layout_detail, name="layout-detail"),
    path("layouts/<slug:kind>/edit/", views.layout_edit, name="layout-edit"),
    path("cases/<int:pk>/<slug:kind>/", views.print_page, name="print"),
]
