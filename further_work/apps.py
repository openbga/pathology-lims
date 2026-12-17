from django.apps import AppConfig


class FurtherWorkConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "further_work"
    verbose_name = "Further work"

    def ready(self):
        from histology.usage import register_block_use

        from . import dashboard, status

        status.register()
        register_block_use(_ordered_from)
        dashboard.register_figures()


def _ordered_from(block_ids):
    from .models import Order

    return set(Order.objects.filter(block_id__in=block_ids).values_list("block_id", flat=True))
