from django.urls import path

from . import charge_views, views

app_name = "billing"
urlpatterns = [
    path("cases/<int:case_id>/", views.details, name="details"),
    path("cases/<int:case_id>/charges/", charge_views.case_lines, name="case-lines"),
    path("cases/<int:case_id>/charges/make/", charge_views.make_lines, name="lines-make"),
    path("cases/<int:case_id>/charges/review/", charge_views.review_lines, name="lines-review"),
    path("cases/<int:case_id>/charges/new/", charge_views.line_add, name="line-add"),
    path("cases/<int:case_id>/charges/<int:pk>/void/", charge_views.line_void, name="line-void"),
    path("charges/", charge_views.line_list, name="lines"),
    path("rules/", charge_views.rule_list, name="rules"),
    path("rules/new/", charge_views.rule_create, name="rule-create"),
    path("rules/<int:pk>/edit/", charge_views.rule_edit, name="rule-edit"),
    path("exports/", charge_views.export_list, name="exports"),
    path("exports/new/", charge_views.export_create, name="export-create"),
    path("exports/<int:pk>/file/", charge_views.export_file, name="export-file"),
]
