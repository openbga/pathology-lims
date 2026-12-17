"""Editable starters for setup_lab. Do not restore a renamed or retired reason."""

from django.db import IntegrityError, transaction
from django.db.models import Q, Value
from django.db.models.functions import Lower

from core.audit import record_event, snapshot

from .models import DeficiencyReason

REASONS = (
    ("MISSING_LABEL", "Missing label"),
    ("LABEL_MISMATCH", "Mismatched label"),
    ("CONTAINER_MISMATCH", "Container and requisition do not match"),
    ("MISSING_REQUISITION", "Missing requisition"),
    ("MISSING_HISTORY", "Missing clinical history"),
    ("FIXATIVE", "Fixative problem"),
    ("LEAK", "Leaking container"),
)


def _missing():
    reasons = DeficiencyReason.objects.alias(lower_name=Lower("name"))
    for code, name in REASONS:
        if not reasons.filter(Q(code=code) | Q(lower_name=Lower(Value(name)))).exists():
            yield code, name


def pending():
    return any(_missing())


@transaction.atomic
def load_for_setup(*, actor, reason):
    """Called only by the installation command, attributed to its administrator."""
    added = 0
    warnings = []
    for code, name in _missing():
        try:
            with transaction.atomic():
                item = DeficiencyReason.objects.create(code=code, name=name)
        except IntegrityError:
            if not DeficiencyReason.objects.filter(Q(code=code) | Q(name__iexact=name)).exists():
                raise
            warnings.append(f"The starter reason {code} was already in use.")
            continue
        record_event(
            actor=actor,
            action="deficiencyreason.created",
            obj=item,
            reason=reason,
            after=snapshot(item),
        )
        added += 1
    return ([f"Added {added} starter deficiency reasons."] if added else []), warnings
