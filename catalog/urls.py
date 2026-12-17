from django.urls import path

from . import turnaround_views, views

app_name = "catalog"
urlpatterns = []
for prefix, route, name in (
    ("case-types", "case-type", "case_type"),
    ("procedures", "procedure", "procedure"),
    ("fixatives", "fixative", "fixative"),
    ("priorities", "priority", "priority"),
    ("sex-values", "sex-value", "sex_value"),
    ("stains", "stain", "stain"),
):
    urlpatterns += [
        path(f"{prefix}/", getattr(views, f"{name}_list"), name=f"{route}-list"),
        path(f"{prefix}/new/", getattr(views, f"{name}_create"), name=f"{route}-create"),
        path(f"{prefix}/<int:pk>/", getattr(views, f"{name}_detail"), name=f"{route}-detail"),
        path(f"{prefix}/<int:pk>/edit/", getattr(views, f"{name}_edit"), name=f"{route}-edit"),
    ]
urlpatterns.append(
    path(
        "stains/<int:pk>/revisions/<int:sequence>/",
        views.stain_revision,
        name="stain-revision",
    )
)
urlpatterns += [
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
