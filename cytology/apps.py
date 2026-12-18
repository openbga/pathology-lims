from django.apps import AppConfig


class CytologyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "cytology"
    verbose_name = "Cytology"

    def ready(self):
        from cases.actions import register_case_action, register_case_panel

        from .dashboard import register_figures
        from .gynecology_views import case_panel as gynecology_panel

        register_case_action("cytology:case", "Cytology", visible_to=_cytology_case)
        register_case_action(
            "cytology:gynecology", "Gynecologic screening", visible_to=_gynecology_case
        )
        register_case_panel("cytology/_case_panel.html", _case_panel)
        register_case_panel("cytology/_gynecology_case_panel.html", gynecology_panel)
        register_figures()


def _cytology_case(user, facts):
    from .permissions import can_review

    return facts.cytology_workflow and can_review(user)


def _gynecology_case(user, facts):
    from .permissions import can_review

    return facts.gynecology_workflow and can_review(user)


def _case_panel(user, facts):
    from django.urls import reverse

    from cases.status import CANCELLED
    from catalog.models import CaseKind

    if facts.case_kind == CaseKind.NONGYN_CYTOLOGY and not facts.cytology_workflow:
        return {"legacy": True}
    if facts.status == CANCELLED and _cytology_case(user, facts):
        return {"history_url": reverse("cytology:case", args=[facts.pk])}
    return None
