from django.urls import path

from . import views

app_name = "dataimport"
urlpatterns = [
    path("", views.index, name="index"),
    path("<slug:kind>/", views.upload, name="upload"),
    path("<slug:kind>/records.csv", views.export, name="export"),
    path("<slug:kind>/example.csv", views.example, name="example"),
]
