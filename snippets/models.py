"""Reusable text identities and their append-only editorial history."""

from django.conf import settings
from django.db import models
from django.utils import timezone

CODE_MAX = 24
TEXT_MAX = 2000
REASON_MAX = 1000
CODE_FORMAT = r"[A-Za-z][A-Za-z0-9-]{0,23}"
CODE_HELP = (
    "Use 1 to 24 characters. Start with a letter A–Z, then use letters, digits or hyphens. "
    "Capitalization does not matter. Leave off the slash."
)
TEXT_HELP = "Use plain reusable text. Leave out patient names, identifiers and case details."
REASON_HELP = "Kept with this snippet's history. Leave out patient names and identifiers."


class Target(models.TextChoices):
    GROSS = "gross", "Gross description"
    DIAGNOSIS = "diagnosis", "Diagnosis"
    MICROSCOPIC = "microscopic", "Microscopic description"
    COMMENT = "comment", "Comment"


class Scope(models.TextChoices):
    PERSONAL = "personal", "Personal"
    SHARED = "shared", "Shared"


class Snippet(models.Model):
    """Identity reserved across retirement. A null owner means the laboratory's shared text."""

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    target = models.CharField(max_length=12, choices=Target)
    procedure = models.ForeignKey(
        "catalog.Procedure", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    code = models.CharField(max_length=CODE_MAX, help_text=CODE_HELP)

    class Meta:
        default_permissions = ()
        ordering = ("code", "target", "pk")
        indexes = [
            models.Index(fields=("target", "owner", "procedure"), name="snip_editor_scope_idx")
        ]
        constraints = [
            models.UniqueConstraint(
                fields=("owner", "target", "procedure", "code"),
                nulls_distinct=False,
                name="snip_code_scope_unique",
            ),
            models.CheckConstraint(
                condition=models.Q(target__in=Target.values),
                name="snip_target_known",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    code__regex=r"^[ABCDEFGHIJKLMNOPQRSTUVWXYZ][ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-]{0,23}$"
                ),
                name="snip_code_canonical",
            ),
            models.CheckConstraint(
                condition=models.Q(procedure__isnull=True)
                | models.Q(owner__isnull=True, target=Target.GROSS),
                name="snip_procedure_shared_gross",
            ),
        ]

    @property
    def scope(self):
        return Scope.SHARED if self.owner_id is None else Scope.PERSONAL

    @property
    def procedure_label(self):
        if self.procedure_id is not None:
            return f"{self.procedure.name} ({self.procedure.code})"
        if self.scope == Scope.SHARED and self.target == Target.GROSS:
            return "Any procedure"
        return ""


class SnippetRevision(models.Model):
    snippet = models.ForeignKey(Snippet, on_delete=models.PROTECT, related_name="revisions")
    sequence = models.PositiveIntegerField()
    text = models.CharField(max_length=TEXT_MAX, help_text=TEXT_HELP)
    retired = models.BooleanField(default=False)
    reason = models.CharField(max_length=REASON_MAX, blank=True, help_text=REASON_HELP)
    recorded_at = models.DateTimeField(default=timezone.now, editable=False)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        default_permissions = ()
        ordering = ("-sequence",)
        constraints = [
            models.UniqueConstraint(fields=("snippet", "sequence"), name="snip_revision_unique"),
            models.CheckConstraint(
                condition=models.Q(sequence__gt=0),
                name="snip_revision_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(text__regex=r"[^[:space:]]"),
                name="snip_revision_text_present",
            ),
            models.CheckConstraint(
                condition=models.Q(sequence=1, reason="", retired=False)
                | (models.Q(sequence__gt=1) & models.Q(reason__regex=r"[^[:space:]]")),
                name="snip_revision_reason_required",
            ),
        ]
