"""The routes of the application plus the one a feature app mounts for withdrawing a file
(attachments/urls.py describes it), for tests that use it: `@pytest.mark.urls(...)`."""

from django.urls import path

from attachments import views
from config.urls import urlpatterns as application_urls

urlpatterns = [
    *application_urls,
    path("files/<int:pk>/withdraw/", views.withdraw, name="file-withdraw"),
]
