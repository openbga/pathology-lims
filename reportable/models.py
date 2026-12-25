"""The laboratory's lists of reportable tumors and the queue of signed cases that match them.

A ReportableList is what one registry asks for: the registry's name and the source of the list. Its
ReportableRules each name a code, the start of a code or a piece of diagnosis text. The product
ships no list, rule or deadline. A rule never changes: it is retired, and a corrected one is added.

A QueuedReport is one signed report version that someone has to report to one registry, or say why
not. It is recorded in the transaction that signs the version (reportable.queue). A case waits once
for each list: a later version takes the place of the one still waiting. Its outcome can be taken
back with a reason, and the audit history keeps every outcome. The database keeps these rules
whatever path makes the change (migration 0002).
"""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

REGISTRY_MAX = 120
SOURCE_MAX = 500
VALUE_MAX = 200
METHOD_MAX = 300
REASON_MAX = 1000
REGISTRY_TAKEN = "Another active list already has this registry name."


class ReportableList(models.Model):
    registry = models.CharField(max_length=REGISTRY_MAX)
    source = models.CharField("Source of the list", max_length=SOURCE_MAX)
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["registry", "pk"]
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                Lower("registry"),
                condition=Q(is_active=True),
                name="reportable_list_active_registry",
                violation_error_message=REGISTRY_TAKEN,
            ),
            models.CheckConstraint(
                condition=Q(registry__regex=r"\S") & Q(source__regex=r"\S"),
                name="reportable_list_given",
            ),
        ]

    def __str__(self):
        return self.registry


class RuleKind(models.TextChoices):
    CODE = "code", "Diagnosis code"
    PREFIX = "prefix", "Diagnosis codes that start with"
    TEXT = "text", "Diagnosis text that contains"


class ReportableRule(models.Model):
    list = models.ForeignKey(ReportableList, on_delete=models.PROTECT, related_name="rules")
    kind = models.CharField("Matches", max_length=10, choices=RuleKind.choices)
    # The code system of a code; none for text.
    system = models.ForeignKey(
        "codes.CodeSystem", on_delete=models.PROTECT, null=True, related_name="+"
    )
    value = models.CharField("Code or text", max_length=VALUE_MAX)
    is_active = models.BooleanField("Active", default=True)

    class Meta:
        ordering = ["list", "kind", "value", "pk"]
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(kind="text", system__isnull=True)
                | Q(kind__in=["code", "prefix"], system__isnull=False),
                name="reportable_rule_system",
            ),
            models.CheckConstraint(condition=Q(value__regex=r"\S"), name="reportable_rule_value"),
            models.UniqueConstraint(
                fields=["list", "kind", "system", "value"],
                condition=Q(is_active=True, system__isnull=False),
                name="reportable_rule_code_once",
            ),
            models.UniqueConstraint(
                "list",
                Lower("value"),
                condition=Q(is_active=True, system__isnull=True),
                name="reportable_rule_text_once",
            ),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} {self.value}"


class Status(models.TextChoices):
    WAITING = "waiting", "To report"
    REPORTED = "reported", "Reported"
    NOT_REPORTABLE = "not_reportable", "Not reportable"
    REPLACED = "replaced", "Replaced by a later report"


UNDECIDED = Q(
    reported_on__isnull=True, method="", reason="", decided_at__isnull=True, decided_by__isnull=True
)
DECIDED = Q(decided_at__isnull=False, decided_by__isnull=False)


class QueuedReport(models.Model):
    list = models.ForeignKey(ReportableList, on_delete=models.PROTECT, related_name="queued")
    case = models.ForeignKey("cases.Case", on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey("reports.ReportVersion", on_delete=models.PROTECT, related_name="+")
    # What matched. Empty for a later report of a case queued before that matches nothing itself.
    rules = models.ManyToManyField(ReportableRule, related_name="+")
    # When the version was signed, or the earlier one it replaced while that was still waiting.
    waiting_since = models.DateTimeField()
    queued_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.WAITING)
    reported_on = models.DateField(null=True)
    # How it was reported, for example the registry's website and its confirmation number.
    method = models.CharField(max_length=METHOD_MAX, blank=True)
    # Why it is not reportable.
    reason = models.TextField(max_length=REASON_MAX, blank=True)
    decided_at = models.DateTimeField(null=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )

    class Meta:
        ordering = ["waiting_since", "pk"]
        default_permissions = ()
        indexes = [models.Index(fields=["status", "waiting_since"], name="reportable_queue")]
        constraints = [
            models.UniqueConstraint(fields=["list", "version"], name="reportable_version_once"),
            models.UniqueConstraint(
                fields=["list", "case"],
                condition=Q(status="waiting"),
                name="reportable_case_waits_once",
            ),
            models.CheckConstraint(
                condition=(Q(status__in=["waiting", "replaced"]) & UNDECIDED)
                | (
                    Q(status="reported", reported_on__isnull=False, method__regex=r"\S", reason="")
                    & DECIDED
                )
                | (
                    Q(
                        status="not_reportable",
                        reported_on__isnull=True,
                        method="",
                        reason__regex=r"\S",
                    )
                    & DECIDED
                ),
                name="reportable_outcome_whole",
            ),
        ]

    def __str__(self):
        return f"Queued report {self.pk}"
