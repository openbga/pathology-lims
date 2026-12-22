"""Revision history for the facts entered on an accessioned part.

The case page records access once for its whole reading. The part projection
exposes neither the case's patient key nor any identifying field. A writer
holds the recorder, the patient key and the case with its part, in that order.
"""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Exists, OuterRef
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from accounts.models import User
from cases import stages
from cases.models import Part
from cases.selectors import case_records
from cases.services import lock_case_parts
from cases.status import closed
from core.audit import record_event
from core.concurrency import at_read_committed, one_reading
from core.signoffs import name_of
from custody.material import valid_id
from jobs.locks import share_lock
from patients.models import Patient
from requisitions.status import issue_sequence, rejected_parts, require_material
from signout.models import Assignment

from .models import PartRecord
from .part_models import ADEQUACY_MAX, REASON_MAX, VOLUME_MAX, VOLUME_PATTERN
from .permissions import can_screen, require_reviewer, require_screener
from .workflow import require_workflow


@dataclass(frozen=True, slots=True)
class Entry:
    pk: int
    number: int
    part_revision: int
    case_revision: int
    volume: str
    volume_value: Decimal | None
    adequacy: str
    reason: str
    recorded_at: datetime
    recorder: str
    recorded_by_id: int


@dataclass(frozen=True, slots=True)
class PartDetails:
    part_id: int
    designator: str
    part_revision: int
    site_text: str
    rejected: bool
    history: tuple[Entry, ...]
    evidence: str

    @property
    def current(self):
        return self.history[0] if self.history else None


def _stale():
    raise ValidationError(
        "This case or part changed. Reopen it to review the current details.", code="stale"
    )


def hold_patient_key(user, case_id):
    """After holding the screener, before lock_case_parts, hold only the key.

    A move locks patients before the case. Waiting for the foreign key check
    at commit could reverse that order. Recheck the link under the case lock.
    """
    require_screener(user)
    if not valid_id(case_id):
        _stale()
    key = case_records(user).filter(pk=case_id).values_list("patient_id", flat=True).first()
    if key is None or not share_lock(Patient, [key]):
        _stale()
    return key


def _context(user, case, *, lock=False):
    from histology.checking import handoffs, histology_work

    work = histology_work(case.pk, lock=lock)
    assigned = Assignment.objects.filter(case_id=case.pk).order_by("-sequence")
    return (
        user.pk,
        name_of(user),
        case.pk,
        case.patient_id,
        case.revision,
        issue_sequence(case.pk),
        handoffs(case.pk),
        work,
        assigned.values_list("pk", flat=True).first(),
    )


@sensitive_variables()
def _evidence(context, part, head):
    facts = (context, part.pk, part.revision, part.site_text, head.pk if head else None)
    return salted_hmac("cytology.part.details", repr(facts), algorithm="sha256").hexdigest()


def _parts(case_id):
    return (
        Part.objects.filter(case_id=case_id)
        .annotate(rejected=Exists(rejected_parts(case_id).filter(part_id=OuterRef("pk"))))
        .order_by("sequence")
        .values_list("pk", "revision", "designator", "site_text", "rejected", named=True)
    )


def _case(user, case_id):
    return (
        case_records(user)
        .filter(pk=case_id, cytology_workflow__isnull=False)
        .annotate(is_closed=closed())
        .values_list("pk", "revision", "patient_id", "is_closed", named=True)
        .first()
    )


@one_reading()
@sensitive_variables()
def part_records(user, case_id):
    """Source and newest-first records, including closed cases and rejected parts."""
    if not valid_id(getattr(user, "pk", None)):
        raise PermissionDenied
    reader = User.objects.only("is_active", "client_id", "first_name", "last_name", "username")
    current = reader.filter(pk=user.pk).first()
    if current is None:
        raise PermissionDenied
    require_reviewer(current)
    case = _case(current, case_id) if valid_id(case_id) else None
    if case is None:
        return ()
    history = defaultdict(list)
    rows = (
        PartRecord.objects.filter(case_id=case.pk)
        .order_by("part_id", "-number")
        .values_list(
            "part_id",
            "pk",
            "number",
            "part_revision",
            "case_revision",
            "volume",
            "volume_value",
            "adequacy",
            "reason",
            "recorded_at",
            "recorder",
            "recorded_by_id",
        )
    )
    for part_id, *values in rows:
        history[part_id].append(Entry(*values))
    context = _context(current, case) if not case.is_closed and can_screen(current) else None
    result = []
    for part in _parts(case.pk):
        entries = tuple(history[part.pk])
        evidence = ""
        if context and not part.rejected and part.site_text.strip():
            evidence = _evidence(context, part, entries[0] if entries else None)
        result.append(
            PartDetails(
                part.pk,
                part.designator,
                part.revision,
                part.site_text,
                part.rejected,
                entries,
                evidence,
            )
        )
    return tuple(result)


@sensitive_variables()
def _text(field, value, limit):
    if not isinstance(value, str) or "\x00" in value or re.search(r"[\ud800-\udfff]", value):
        raise ValidationError({field: "Enter text."})
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(value) > limit:
        raise ValidationError({field: f"Keep this to {limit} characters."})
    return value


@sensitive_variables()
def _details(prior, volume, adequacy, reason):
    volume = _text("volume", volume, VOLUME_MAX)
    if volume and (not re.fullmatch(VOLUME_PATTERN, volume) or not Decimal(volume).is_finite()):
        raise ValidationError(
            {"volume": "Enter zero or more mL with up to 12 digits before the point and 6 after."}
        )
    adequacy = _text("adequacy", adequacy, ADEQUACY_MAX)
    reason = _text("reason", reason, REASON_MAX)
    if prior is None:
        if not volume and not adequacy:
            raise ValidationError("Enter the volume, the adequacy or both.", code="empty")
    else:
        if (volume, adequacy) == (prior.volume, prior.adequacy):
            raise ValidationError("The part details are unchanged.", code="unchanged")
        if not reason:
            raise ValidationError({"reason": "Give the reason for the correction."})
    return {"volume": volume, "adequacy": adequacy, "reason": reason}


@sensitive_variables()
def _append(user, case, part, prior, values):
    # An outer transaction may already have set its constraints immediate.
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS cytology_part_audited DEFERRED")
    row = PartRecord.objects.create(
        case_id=case.pk,
        case_revision=case.revision,
        patient_id=case.patient_id,
        part_id=part.pk,
        part_revision=part.revision,
        number=prior.number + 1 if prior else 1,
        previous_id=prior.pk if prior else None,
        recorded_by=user,
        recorder=name_of(user),
        **values,
    )
    record_event(
        actor=user,
        action="cytology.part_corrected" if prior else "cytology.part_recorded",
        obj=row,
        after={
            "case": row.case_id,
            "case_revision": row.case_revision,
            "part": row.part_id,
            "part_revision": row.part_revision,
            "number": row.number,
            "previous": row.previous_id,
            "volume": row.volume,
            "adequacy": row.adequacy,
        },
        reason=row.reason,
    )
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS cytology_part_audited IMMEDIATE")
        cursor.execute("SET CONSTRAINTS cytology_part_audited DEFERRED")
    return row


@transaction.atomic
@sensitive_variables()
@stages.follow
def record_part(*, actor, case_id, part_id, evidence, volume="", adequacy="", reason=""):
    """Record the complete values for this part, correcting a previous entry with a reason."""
    if not at_read_committed():
        raise ValidationError("Part records require READ COMMITTED isolation.")
    user = hold_actor(actor) if valid_id(getattr(actor, "pk", None)) else None
    if user is None:
        raise PermissionDenied
    patient_key = hold_patient_key(user, case_id)
    if (
        not valid_id(part_id)
        or not isinstance(evidence, str)
        or len(evidence) != 64
        or not evidence.isascii()
    ):
        _stale()
    lock_case_parts(actor=user, case_id=case_id, part_ids=[part_id])
    require_workflow(case_id)
    require_material(case_id, [part_id])
    case = _case(user, case_id)
    if case is None or case.is_closed or case.patient_id != patient_key:
        _stale()
    part = _parts(case.pk).get(pk=part_id)
    if not part.site_text.strip():
        raise ValidationError("Correct the part source on the case first.", code="source")
    prior = PartRecord.objects.filter(part_id=part_id).order_by("-number").first()
    expected = _evidence(_context(user, case, lock=True), part, prior)
    if not constant_time_compare(evidence, expected):
        _stale()
    values = _details(prior, volume, adequacy, reason)
    try:
        return _append(user, case, part, prior, values)
    except IntegrityError as exc:
        if (
            getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
            == "cytology_part_time"
        ):
            raise ValidationError(
                "The server clock is behind the recorded work. Try again later.", code="time_order"
            ) from None
        raise
