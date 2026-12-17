from django.urls import path

from . import views

app_name = "access_review"
urlpatterns = [
    path("", views.workspace, name="workspace"),
    path("people/<int:person>/", views.workspace, name="person"),
    path("patients/<int:patient>/", views.workspace, name="patient"),
    path("patients/<int:pk>/reveal/", views.reveal, name="reveal"),
    path("findings/", views.findings, name="findings"),
    path("findings/<int:pk>/", views.finding, name="finding"),
]
