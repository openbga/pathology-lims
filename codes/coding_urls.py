from django.urls import path

from . import coding_views

app_name = "coding"
urlpatterns = [
    path("uncoded/", coding_views.uncoded, name="uncoded"),
    path("cases/<int:pk>/", coding_views.case_coding_page, name="case"),
    path("cases/<int:pk>/parts/<int:part_pk>/add/", coding_views.site_code_add, name="site-add"),
    path(
        "cases/<int:pk>/diagnoses/<int:draft_pk>/add/",
        coding_views.diagnosis_code_add,
        name="diagnosis-add",
    ),
    path("cases/<int:pk>/codes/<int:value_pk>/remove/", coding_views.code_remove, name="remove"),
]
