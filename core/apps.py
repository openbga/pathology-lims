from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        # The PDF renderer is imported once, here, before anything is served (core.pdf): no
        # request imports it, and the process-wide image setting its import changes is put back.
        from . import pdf

        pdf.load_renderer()
