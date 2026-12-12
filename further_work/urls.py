from django.urls import include, path

from . import views

app_name = "further_work"

urlpatterns = [
    path("cases/<int:case_id>/order/", views.order, name="order"),
    path("cases/<int:case_id>/orders/<int:order_id>/", views.detail, name="detail"),
]

urlpatterns += [path("", include("further_work.queue_urls"))]
