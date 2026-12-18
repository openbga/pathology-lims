from django.db import models

from .correlation_models import CorrelationKind as CorrelationKind
from .correlation_models import CorrelationOutcome as CorrelationOutcome
from .correlation_models import CorrelationReview as CorrelationReview
from .correlation_models import CorrelationRow as CorrelationRow
from .gynecology_models import GynecologyHistory as GynecologyHistory
from .part_models import PartRecord as PartRecord
from .primary_models import GynecologyScreen as GynecologyScreen
from .primary_models import GynecologyScreenSlide as GynecologyScreenSlide
from .primary_models import PrimaryAction as PrimaryAction
from .rescreen_models import RescreenAction as RescreenAction
from .rescreen_models import RescreenDecision as RescreenDecision
from .rescreen_models import RescreenDraw as RescreenDraw
from .rescreen_models import RescreenEnrollment as RescreenEnrollment
from .rescreen_models import RescreenMark as RescreenMark
from .rescreen_models import RescreenPolicy as RescreenPolicy
from .rescreen_models import RescreenResult as RescreenResult
from .screen_models import Screening as Screening
from .screen_models import ScreeningAction as ScreeningAction
from .screen_models import ScreeningSlide as ScreeningSlide
from .workload_models import WorkloadDay as WorkloadDay
from .workload_models import WorkloadLimit as WorkloadLimit
from .workload_models import WorkloadPolicy as WorkloadPolicy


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


class GynecologyWorkflow(models.Model):
    """Accession marker for new gynecologic cases. Earlier cases keep their route."""

    case = models.OneToOneField(
        "cases.Case",
        primary_key=True,
        on_delete=models.PROTECT,
        related_name="gynecology_workflow",
    )

    class Meta:
        default_permissions = ()
