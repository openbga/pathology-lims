"""The code systems a laboratory loads under its own licence, and their concepts.

The product ships no code system and no concept (AGENTS.md rule 6, open decision 5): a supervisor
records a code system (its name, canonical address and licence note) and loads its concepts from
the laboratory's own CSV file (codes.loading). Each load is kept with its version, the file's name
and SHA-256, its counts, who loaded it and when. A concept is never deleted: one missing from a
later load is retired and kept, and one that comes back is restored. Every change a load makes to
a concept is kept as a ConceptChange of that load.

Loads and concept changes never change and are never deleted; a code system and a concept are
never deleted, and a concept's code and code system never change (the database refuses all of
these: migration 0002). Pages are in codes.views; every change goes through codes.services, which
audits it.
"""

from django.conf import settings
from django.core.validators import MaxLengthValidator, RegexValidator
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

NAME_MAX = 120
ADDRESS_MAX = 255
VERSION_MAX = 60
CODE_MAX = 100
DISPLAY_MAX = 500
NOTE_MAX = 2000

# A canonical address is one token without spaces: a web address (https://...) or another URI
# (urn:oid:...), as the code system's publisher writes it.
ADDRESS_PATTERN = r"^[A-Za-z][A-Za-z0-9+.-]*:\S+$"
address_format = RegexValidator(
    ADDRESS_PATTERN,
    "Give the address as its publisher writes it, such as https://example.org/codes or "
    "urn:oid:1.2.3, without spaces.",
)


class CodeSystem(models.Model):
    """A code system the laboratory has loaded, or is about to, under its own licence."""

    name = models.CharField(
        max_length=NAME_MAX,
        help_text="The name staff see, for example the laboratory's site codes.",
    )
    address = models.CharField(
        "Canonical address",
        max_length=ADDRESS_MAX,
        unique=True,
        validators=[address_format],
        help_text="The address the code system's publisher gives it, such as "
        "https://example.org/codes or urn:oid:1.2.3. Another code system cannot use it.",
        error_messages={"unique": "Another code system already uses this address."},
    )
    licence_note = models.TextField(
        "Licence note",
        max_length=NOTE_MAX,
        validators=[MaxLengthValidator(NOTE_MAX)],
        help_text="Under which licence or agreement the laboratory loads and uses these codes, and "
        "who holds it. Write none needed for the laboratory's own codes.",
    )
    version = models.CharField(
        "Version loaded",
        max_length=VERSION_MAX,
        blank=True,
        help_text="The version of the latest load. Empty until concepts are loaded.",
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                condition=Q(is_active=True),
                name="codesystem_active_name",
                violation_error_message="Another active code system already has this name.",
            ),
            models.CheckConstraint(
                condition=Q(address__regex=ADDRESS_PATTERN),
                name="codesystem_address_format",
                violation_error_message="Give the canonical address without spaces.",
            ),
        ]

    def __str__(self):
        return self.name


class ConceptLoad(models.Model):
    """One load of a code system's concepts from a CSV file: numbered from 1 for each code
    system, with what it changed. Append-only (migration 0002)."""

    system = models.ForeignKey(CodeSystem, on_delete=models.PROTECT, related_name="loads")
    sequence = models.PositiveIntegerField()
    version = models.CharField(max_length=VERSION_MAX)
    file_name = models.CharField(max_length=255)
    file_sha256 = models.CharField(max_length=64)
    rows = models.PositiveIntegerField()
    added = models.PositiveIntegerField()
    changed = models.PositiveIntegerField()
    retired = models.PositiveIntegerField()
    restored = models.PositiveIntegerField()
    reason = models.TextField(blank=True)
    loaded_at = models.DateTimeField(default=timezone.now)
    loaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["system", "-sequence"]
        constraints = [
            models.UniqueConstraint(fields=["system", "sequence"], name="conceptload_sequence"),
            models.CheckConstraint(
                condition=Q(sequence__gte=1), name="conceptload_sequence_positive"
            ),
            models.CheckConstraint(
                condition=Q(file_sha256__regex=r"^[0-9a-f]{64}$"), name="conceptload_sha256"
            ),
            models.CheckConstraint(condition=~Q(version=""), name="conceptload_version"),
        ]

    def __str__(self):
        return f"{self.system} load {self.sequence}"


class Concept(models.Model):
    """A code of a code system with the text it displays, as the latest load that changed it gave
    them. Retired when a later load leaves it out; never deleted."""

    system = models.ForeignKey(CodeSystem, on_delete=models.PROTECT, related_name="concepts")
    code = models.CharField(max_length=CODE_MAX)
    display = models.CharField(max_length=DISPLAY_MAX)
    is_active = models.BooleanField("Active", default=True)
    # The load that last added, changed, retired or restored it.
    load = models.ForeignKey(ConceptLoad, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["system", "code"]
        constraints = [
            models.UniqueConstraint(fields=["system", "code"], name="concept_code"),
            models.CheckConstraint(condition=~Q(code=""), name="concept_code_present"),
        ]
        indexes = [models.Index(fields=["system", "is_active", "code"], name="concept_status")]

    def __str__(self):
        return f"{self.code} {self.display}"


class ChangeKind(models.TextChoices):
    ADDED = "added", "Added"
    CHANGED = "changed", "Display changed"
    RETIRED = "retired", "Retired"
    RESTORED = "restored", "Restored"


class ConceptChange(models.Model):
    """What one load did to one concept, with the display text before and after. Append-only
    (migration 0002)."""

    load = models.ForeignKey(ConceptLoad, on_delete=models.PROTECT, related_name="changes")
    concept = models.ForeignKey(Concept, on_delete=models.PROTECT, related_name="changes")
    kind = models.CharField(max_length=10, choices=ChangeKind.choices)
    display_before = models.CharField(max_length=DISPLAY_MAX, blank=True)
    display_after = models.CharField(max_length=DISPLAY_MAX)

    class Meta:
        ordering = ["load", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["load", "concept"], name="conceptchange_once"),
            models.CheckConstraint(
                condition=Q(kind__in=ChangeKind.values), name="conceptchange_kind"
            ),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} in load {self.load_id}"
