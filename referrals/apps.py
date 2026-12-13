from django.apps import AppConfig


class ReferralsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "referrals"
    verbose_name = "Referrals"

    def ready(self):
        from histology.usage import register_block_use

        from .guards import blocks_out

        register_block_use(blocks_out)
