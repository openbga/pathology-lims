from django.apps import AppConfig


class SignoutConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "signout"
    verbose_name = "Sign-out"

    def ready(self):
        # A link from a case's page to its review page (assignment, and later the diagnosis),
        # for every staff role that reads the case; the page checks its own permissions.
        from cases.actions import register_case_action, register_case_panel

        register_case_action("signout:case", "Pathologist", visible_to=_always)
        register_case_panel("signout/_cancelled_markers.html", _cancelled_markers)

        # My cases ready for review and in histology, the second reviews that wait for the reader,
        # and Unassigned cases ready for review, on the dashboards (core.dashboards).
        from .dashboard import register_figures

        register_figures()


def _always(user, facts):
    return True


def _cancelled_markers(reader, facts):
    from cases.status import CANCELLED

    from .marker_selectors import outputs

    if facts.status == CANCELLED:
        rows = tuple(row for row in outputs(reader, facts.pk) if row.history)
        return rows or None
    return None
