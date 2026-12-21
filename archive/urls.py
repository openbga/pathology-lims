from django.urls import path

from . import disposal_views, loan_views, views

app_name = "archive"
urlpatterns = [
    path("", views.boxes, name="boxes"),
    path("find/", views.find, name="find"),
    path("boxes/new/", views.box_create, name="box-create"),
    path("boxes/<int:pk>/", views.box, name="box"),
    path("boxes/<int:pk>/move/", views.box_move, name="box-move"),
    path("boxes/<int:pk>/items/<int:filing_id>/remove/", views.remove, name="remove"),
    path("loans/", loan_views.loan_list, name="loans"),
    path("loans/new/", loan_views.loan_create, name="loan-create"),
    path("loans/<int:pk>/", loan_views.loan, name="loan"),
    path("loans/<int:pk>/record/", loan_views.loan_authorize, name="loan-authorize"),
    path("loans/<int:pk>/cancel/", loan_views.loan_cancel, name="loan-cancel"),
    path("loans/<int:pk>/return/", loan_views.loan_return, name="loan-return"),
    path("disposals/", disposal_views.disposal_list, name="disposals"),
    path("disposals/due/", disposal_views.due_list, name="disposal-due"),
    path("disposals/new/", disposal_views.disposal_authorize, name="disposal-authorize"),
    path("disposals/<int:pk>/", disposal_views.disposal, name="disposal"),
    path("disposals/<int:pk>/record/", disposal_views.disposal_record, name="disposal-record"),
    path("disposals/<int:pk>/cancel/", disposal_views.disposal_cancel, name="disposal-cancel"),
]
