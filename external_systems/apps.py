from django.apps import AppConfig


class ExternalSystemsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "external_systems"
    verbose_name = "External systems"

    def ready(self):
        # Links from a case's page to its Slide images and Other system identifiers pages, for every
        # staff role that reads it.
        from cases.actions import register_case_action

        register_case_action("external_systems:images", "Slide images", visible_to=_always)
        register_case_action(
            "external_systems:identifiers",
            "Other system identifiers",
            visible_to=_always,
            clinical=True,
        )


def _always(user, facts):
    return True
