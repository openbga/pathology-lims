"""File downloads, mounted at /attachments/ (config/urls.py).

Withdrawing a file (views.withdraw) is a page of the record the file belongs to: a feature app
mounts it among its own routes, so the page marks that app's navigation item, for example
`path("<int:pk>/files/<int:file_pk>/withdraw/", withdraw_file, name="file-withdraw")` with a
small view that calls attachments.views.withdraw(request, file_pk).
"""

from django.urls import path

from . import views

app_name = "attachments"
urlpatterns = [
    path("<int:pk>/", views.download, name="download"),
]
