"""The gynecologic route of an already scoped case is fixed at accession."""

from .models import GynecologyWorkflow


def is_gynecologic(case):
    return GynecologyWorkflow.objects.filter(case_id=getattr(case, "pk", case)).exists()
