from django.urls import path

from . import diagnosis_views, marker_views, relation_views, review_views, views

app_name = "signout"
urlpatterns = [
    path("", views.worklist, name="worklist"),
    path("unassigned/", views.unassigned, name="unassigned"),
    path("cases/<int:pk>/", views.case_page, name="case"),
    path("cases/<int:pk>/assign/", views.assign, name="assign"),
    path("cases/<int:pk>/take/", views.take, name="take"),
    path("cases/<int:pk>/take-now/", views.take_from_list, name="take-now"),
    path("cases/<int:pk>/diagnoses/new/", diagnosis_views.diagnosis_new, name="diagnosis-new"),
    path(
        "cases/<int:pk>/diagnoses/<int:draft_pk>/",
        diagnosis_views.diagnosis_edit,
        name="diagnosis-edit",
    ),
    path(
        "cases/<int:pk>/diagnoses/<int:draft_pk>/remove/",
        diagnosis_views.diagnosis_remove,
        name="diagnosis-remove",
    ),
    path(
        "cases/<int:pk>/previous/<int:prior_pk>/",
        relation_views.previous_relation,
        name="previous-relation",
    ),
    path("cases/<int:pk>/preview/", diagnosis_views.preview, name="preview"),
    path("cases/<int:pk>/second-reviews/new/", review_views.ask, name="review-ask"),
    path(
        "cases/<int:pk>/second-reviews/<int:review_pk>/reply/",
        review_views.reply,
        name="review-reply",
    ),
    path(
        "cases/<int:pk>/second-reviews/<int:review_pk>/close/",
        review_views.close,
        name="review-close",
    ),
    path(
        "cases/<int:pk>/markers/slides/<int:slide_pk>/",
        marker_views.marker_slide,
        name="marker-slide",
    ),
    path(
        "cases/<int:pk>/markers/completions/<int:completion_pk>/",
        marker_views.marker_completion,
        name="marker-completion",
    ),
]
