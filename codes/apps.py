from django.apps import AppConfig


class CodesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "codes"
    verbose_name = "Code systems"

    def ready(self):
        # A link from a case's page to its Coding page (codes.coding_views), for every staff role
        # that reads the case; the page checks its own permissions.
        from cases.actions import register_case_action

        register_case_action("coding:case", "Coding", visible_to=_always)


def _always(user, facts):
    return True
