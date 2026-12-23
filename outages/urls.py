from django.urls import path

from . import views

app_name = "outages"
urlpatterns = [
    path("", views.outage_list, name="list"),
    path("new/", views.outage_open, name="open"),
    path("<int:pk>/", views.outage, name="outage"),
    path("<int:pk>/correct/", views.outage_correct, name="correct"),
    path("<int:pk>/close/", views.outage_close, name="close"),
    path("<int:pk>/reopen/", views.outage_reopen, name="reopen"),
    path("<int:pk>/receipts/new/", views.receipt_enter, name="receipt-enter"),
    path("receipts/<int:pk>/", views.receipt, name="receipt"),
    path("receipts/<int:pk>/correct/", views.receipt_correct, name="receipt-correct"),
    path("receipts/<int:pk>/match/", views.receipt_match, name="receipt-match"),
    path("receipts/<int:pk>/confirm/", views.receipt_confirm, name="receipt-confirm"),
    path("receipts/<int:pk>/no-case/", views.receipt_without_case, name="receipt-without-case"),
    path("receipts/<int:pk>/accession/", views.receipt_accession, name="receipt-accession"),
]
