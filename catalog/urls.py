from django.urls import path

from . import (
    clinical_views,
    gynecology_views,
    report_template_editor,
    report_template_views,
    turnaround_views,
    views,
)

app_name = "catalog"
urlpatterns = []
for prefix, route, name in (
    ("case-types", "case-type", "case_type"),
    ("procedures", "procedure", "procedure"),
    ("fixatives", "fixative", "fixative"),
    ("priorities", "priority", "priority"),
    ("sex-values", "sex-value", "sex_value"),
    ("stains", "stain", "stain"),
    ("marker-choices", "marker-choice", "marker_choice"),
    ("marker-panels", "marker-panel", "marker_panel"),
    ("deficiency-reasons", "deficiency-reason", "deficiency_reason"),
    ("amendment-categories", "amendment-category", "amendment_category"),
    ("remote-sites", "remote-site", "remote_site"),
):
    urlpatterns += [
        path(f"{prefix}/", getattr(views, f"{name}_list"), name=f"{route}-list"),
        path(f"{prefix}/new/", getattr(views, f"{name}_create"), name=f"{route}-create"),
        path(f"{prefix}/<int:pk>/", getattr(views, f"{name}_detail"), name=f"{route}-detail"),
        path(f"{prefix}/<int:pk>/edit/", getattr(views, f"{name}_edit"), name=f"{route}-edit"),
    ]
for prefix, route, name in (
    ("clinical-tests", "clinical-test", "test"),
    ("clinical-sections", "clinical-section", "section"),
    ("specimen-types", "specimen-type", "specimen_type"),
    ("units", "unit", "unit"),
):
    urlpatterns += [
        path(f"{prefix}/", getattr(clinical_views, f"{name}_list"), name=f"{route}-list"),
        path(f"{prefix}/new/", getattr(clinical_views, f"{name}_create"), name=f"{route}-create"),
        path(
            f"{prefix}/<int:pk>/", getattr(clinical_views, f"{name}_detail"), name=f"{route}-detail"
        ),
        path(
            f"{prefix}/<int:pk>/edit/",
            getattr(clinical_views, f"{name}_edit"),
            name=f"{route}-edit",
        ),
    ]
urlpatterns += [
    path(
        "clinical-tests/<int:pk>/versions/<int:sequence>/",
        clinical_views.test_version,
        name="clinical-test-version",
    ),
    path(
        "clinical-tests/<int:pk>/fields/new/",
        clinical_views.field_create,
        name="result-field-create",
    ),
    path(
        "clinical-tests/<int:pk>/fields/<int:field_pk>/edit/",
        clinical_views.field_edit,
        name="result-field-edit",
    ),
    path(
        "clinical-tests/<int:pk>/fields/<int:field_pk>/intervals/new/",
        clinical_views.interval_create,
        name="reference-interval-create",
    ),
    path(
        "clinical-tests/<int:pk>/intervals/<int:interval_pk>/retire/",
        clinical_views.interval_retire,
        name="reference-interval-retire",
    ),
]
urlpatterns.append(
    path(
        "stains/<int:pk>/revisions/<int:sequence>/",
        views.stain_revision,
        name="stain-revision",
    )
)
urlpatterns += [
    path(
        "marker-choices/<int:pk>/history/",
        views.marker_choice_history,
        name="marker-choice-history",
    ),
    path(
        "marker-panels/<int:pk>/history/", views.marker_panel_history, name="marker-panel-history"
    ),
    path("turnaround/", turnaround_views.turnaround, name="turnaround"),
    path("turnaround/working-days/", turnaround_views.working_days_edit, name="working-days-edit"),
    path(
        "turnaround/targets/new/", turnaround_views.target_create, name="turnaround-target-create"
    ),
    path(
        "turnaround/targets/<int:pk>/edit/",
        turnaround_views.target_edit,
        name="turnaround-target-edit",
    ),
]
urlpatterns += [
    path("gynecology-choices/", gynecology_views.choice_list, name="gynecology-choice-list"),
    path("gynecology-choices/new/", gynecology_views.choice_form, name="gynecology-choice-create"),
    path(
        "gynecology-choices/<int:pk>/",
        gynecology_views.choice_detail,
        name="gynecology-choice-detail",
    ),
    path(
        "gynecology-choices/<int:pk>/edit/",
        gynecology_views.choice_form,
        name="gynecology-choice-edit",
    ),
    path(
        "gynecology-choices/<int:pk>/history/",
        gynecology_views.choice_history,
        name="gynecology-choice-history",
    ),
    path(
        "gynecology-authority/", gynecology_views.authority_list, name="gynecology-authority-list"
    ),
    path(
        "gynecology-authority/<int:pk>/",
        gynecology_views.authority_detail,
        name="gynecology-authority-detail",
    ),
    path(
        "gynecology-authority/<int:pk>/grant/",
        gynecology_views.authority_form,
        {"granted": True},
        name="gynecology-authority-grant",
    ),
    path(
        "gynecology-authority/<int:pk>/withdraw/",
        gynecology_views.authority_form,
        {"granted": False},
        name="gynecology-authority-withdraw",
    ),
]
urlpatterns += [
    path("report-templates/", report_template_views.template_list, name="report-template-list"),
    path("report-templates/new/", report_template_editor.form, name="report-template-create"),
    path(
        "report-templates/import/",
        report_template_editor.import_file,
        name="report-template-import",
    ),
    path(
        "report-templates/<int:pk>/edit/",
        report_template_editor.form,
        name="report-template-edit",
    ),
    path(
        "report-templates/<int:pk>/retire/",
        report_template_editor.retire,
        name="report-template-retire",
    ),
    path(
        "report-templates/<int:pk>/",
        report_template_views.template_detail,
        name="report-template-detail",
    ),
    path(
        "report-templates/<int:pk>/history/",
        report_template_views.template_history,
        name="report-template-history",
    ),
    path(
        "report-templates/<int:pk>/versions/<int:sequence>/",
        report_template_views.template_version,
        name="report-template-version",
    ),
    path(
        "report-templates/<int:pk>/versions/<int:sequence>/file/",
        report_template_views.template_file,
        name="report-template-file",
    ),
]
