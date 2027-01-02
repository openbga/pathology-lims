from django.apps import AppConfig


class ReferralsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "referrals"
    verbose_name = "Referrals"

    def ready(self):
        from histology.usage import register_block_use

        from .guards import blocks_out
        from .source_files import register_sources

        register_block_use(blocks_out)
        register_sources()

        from cases.actions import register_case_panel

        from .dispatch_views import case_panel

        register_case_panel("referrals/dispatch_case_panel.html", case_panel)

        from .dashboard import register_figures

        register_figures()
