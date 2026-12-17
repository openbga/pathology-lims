from django.urls import path

from . import queue_views

urlpatterns = [
    path("waiting/", queue_views.waiting, name="waiting"),
    path("queue/", queue_views.queue, name="queue"),
    path("awaiting/", queue_views.awaiting, name="awaiting"),
]
