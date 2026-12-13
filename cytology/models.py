from django.db import models

from .part_models import PartRecord as PartRecord


class Workflow(models.Model):
    """A new non-gynecologic case, attributed and dated by the accession itself.

    Migration 0001 creates the marker as part of the case insert. Earlier cases
    keep their original workflow, including any already in progress.
    """

    case = models.OneToOneField(
        "cases.Case",
        primary_key=True,
        on_delete=models.PROTECT,
        related_name="cytology_workflow",
    )

    class Meta:
        default_permissions = ()
