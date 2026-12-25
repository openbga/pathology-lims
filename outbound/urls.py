from django.urls import path

from . import views

app_name = "outbound"
urlpatterns = [
    path("", views.message_list, name="messages"),
    path("<int:pk>/", views.message, name="message"),
    path("<int:pk>/resend/", views.resend, name="resend"),
    path("targets/", views.target_list, name="targets"),
    path("targets/new/", views.target_form, name="target-create"),
    path("targets/<int:pk>/edit/", views.target_form, name="target-edit"),
]
