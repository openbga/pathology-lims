from django.urls import path

from . import views

app_name = "signout"
urlpatterns = [
    path("", views.worklist, name="worklist"),
    path("unassigned/", views.unassigned, name="unassigned"),
    path("cases/<int:pk>/", views.case_page, name="case"),
    path("cases/<int:pk>/assign/", views.assign, name="assign"),
    path("cases/<int:pk>/take/", views.take, name="take"),
    path("cases/<int:pk>/take-now/", views.take_from_list, name="take-now"),
]
