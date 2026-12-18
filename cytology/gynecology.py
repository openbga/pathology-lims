"""Gynecologic case history for the staff case record.

The page records the read once for the case. Accessions and corrections save a
complete, attributable revision. Blank answers stay blank. The source remains
the part's own site text, with its separate correction history.
"""

from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from accounts.models import User
from cases.models import Part
from cases.permissions import can_accession, require_accessioner
from cases.status import closed
from core.audit import record_event
from core.concurrency import at_read_committed, one_reading
from core.signoffs import name_of
from histology.models import Slide, SlideKind
from jobs.locks import share_lock
from patients.models import Patient
from requisitions.status import issue_sequence, rejected_parts

from .gynecology_models import LABEL_MAX, OTHER_MAX, REASON_MAX, TEXT_MAX
from .models import GynecologyHistory, GynecologyWorkflow

PREPARATION_CHOICES = (
    (SlideKind.SMEAR, "Conventional"),
    (SlideKind.LIQUID_BASED, "Liquid-based"),
)
TEXT_FIELDS = (
    "last_menstrual_period",
    "prior_abnormal_reports",
    "treatment",
    "biopsy",
    "adjunct_tests",
)


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    pk: int
    number: int
    previous_id: int | None
    case_revision: int
    recorded_at: datetime
    recorder: str
    recorded_by_id: int
    reason: str
    last_menstrual_period: str
    prior_abnormal_reports: str
    treatment: str
    biopsy: str
    adjunct_tests: str
    other_history: list[dict[str, str]]
    preparations: dict[int, str]


@dataclass(frozen=True, slots=True)
class Source:
    part_id: int
    designator: str
    site_text: str
    part_revision: int
    rejected: bool
    has_slides: bool
    preparation: str

    @property
    def fixed(self):
        return self.rejected or self.has_slides


@dataclass(frozen=True, slots=True)
class CaseHistory:
    history: tuple[HistoryEntry, ...]
    parts: tuple[Source, ...]
    evidence: str

    @property
    def current(self):
        return self.history[0] if self.history else None


def workflow():
    """Case predicate for lists and stages, independent of the catalog."""
    return Q(Exists(GynecologyWorkflow.objects.filter(case_id=OuterRef("pk"))))


def is_gynecologic(case):
    """The route of an already scoped case, fixed at accession."""
    return GynecologyWorkflow.objects.filter(case_id=getattr(case, "pk", case)).exists()


def _methods(stored):
    return {int(key): value for key, value in stored.items()}


def latest_preparations(case_id):
    """History id and part methods for material work on an already scoped case."""
    head = (
        GynecologyHistory.objects.filter(case_id=case_id)
        .order_by("-number")
        .values_list("pk", "preparations")
        .first()
    )
    return (head[0], _methods(head[1])) if head else (None, {})


def _case(user, case_id):
    from cases.selectors import case_records
    from custody.material import valid_id

    scope = case_records(user)
    if not valid_id(case_id):
        return None
    return (
        scope.filter(workflow(), pk=case_id)
        .annotate(is_closed=closed())
        .values_list("pk", "revision", "patient_id", "is_closed", named=True)
        .first()
    )


@sensitive_variables()
def _sources(case_id, methods):
    parts = (
        Part.objects.filter(case_id=case_id)
        .annotate(
            rejected=Exists(rejected_parts(case_id).filter(part_id=OuterRef("pk"))),
            has_slides=Exists(Slide.objects.filter(part_id=OuterRef("pk"))),
        )
        .order_by("sequence")
        .values_list("pk", "designator", "site_text", "revision", "rejected", "has_slides")
    )
    return tuple(Source(*part, methods.get(part[0], "")) for part in parts)


@sensitive_variables()
def _evidence(user, case, parts, head_id):
    facts = (
        user.pk,
        name_of(user),
        case.pk,
        case.patient_id,
        case.revision,
        issue_sequence(case.pk),
        parts,
        head_id,
    )
    return salted_hmac("cytology.gynecology", repr(facts), algorithm="sha256").hexdigest()


@one_reading()
@sensitive_variables()
def history_for_case(user, case_id):
    """Read the case's history, including earlier entries and closed cases, without identifiers."""
    from custody.material import valid_id

    if not valid_id(getattr(user, "pk", None)):
        raise PermissionDenied
    current = (
        User.objects.filter(pk=user.pk)
        .only("is_active", "client_id", "first_name", "last_name", "username")
        .first()
    )
    if current is None:
        raise PermissionDenied
    case = _case(current, case_id)
    if case is None:
        return None
    rows = (
        GynecologyHistory.objects.filter(case_id=case.pk)
        .order_by("-number")
        .values(
            "pk",
            "number",
            "previous_id",
            "case_revision",
            "recorded_at",
            "recorder",
            "recorded_by_id",
            "reason",
            *TEXT_FIELDS,
            "other_history",
            "preparations",
        )
    )
    entries = []
    for row in rows:
        row["preparations"] = _methods(row["preparations"])
        entries.append(HistoryEntry(**row))
    head = entries[0] if entries else None
    parts = _sources(case.pk, head.preparations if head else {})
    evidence = ""
    if not case.is_closed and can_accession(current):
        evidence = _evidence(current, case, parts, head.pk if head else None)
    return CaseHistory(tuple(entries), parts, evidence)


def _stale():
    raise ValidationError(
        "This case or its history changed. Reopen the case to review it.", code="stale"
    )


@sensitive_variables()
def _other_history(rows):
    from .parts import _text

    if not isinstance(rows, (list, tuple)) or len(rows) > OTHER_MAX:
        raise ValidationError({"other_history": f"Enter up to {OTHER_MAX} other history fields."})
    result = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"label", "value"}:
            raise ValidationError({"other_history": "Give each field a label and a value."})
        label = _text("other_history", row["label"], LABEL_MAX)
        if not label:
            raise ValidationError({"other_history": "Give each field a label."})
        result.append({"label": label, "value": _text("other_history", row["value"], TEXT_MAX)})
    return result


@sensitive_variables()
def _preparations(parts, methods):
    from custody.material import valid_id

    expected = {part.part_id for part in parts if not part.rejected or part.preparation}
    if (
        not isinstance(methods, dict)
        or not all(valid_id(key) for key in methods)
        or set(methods) != expected
    ):
        raise ValidationError({"preparations": "Give the preparation for each available part."})
    choices = dict(PREPARATION_CHOICES)
    for part in parts:
        method = methods.get(part.part_id, "")
        if part.fixed and method != part.preparation:
            raise ValidationError(
                {"preparations": "A rejected part or a part with slides keeps its preparation."}
            )
        if not part.rejected and (not isinstance(method, str) or method not in choices):
            raise ValidationError({"preparations": "Choose conventional or liquid-based."})
        if not part.rejected and not part.site_text.strip():
            raise ValidationError({"preparations": "Correct the part source on the case first."})
    return {str(part_id): method for part_id, method in methods.items()}


@sensitive_variables()
def _append(user, case, prior, values, reason):
    # Keep this entry and its audit inseparable even in a caller using immediate constraints.
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS cytology_gynecology_audited DEFERRED")
    row = GynecologyHistory.objects.create(
        case_id=case.pk,
        case_revision=case.revision,
        patient_id=case.patient_id,
        number=prior.number + 1 if prior else 1,
        previous=prior,
        recorded_by=user,
        recorder=name_of(user),
        reason=reason,
        **values,
    )
    record_event(
        actor=user,
        action="cytology.gynecology_corrected" if prior else "cytology.gynecology_recorded",
        obj=row,
        after={
            "case": row.case_id,
            "case_revision": row.case_revision,
            "number": row.number,
            "previous": row.previous_id,
            **values,
        },
        reason=row.reason,
    )
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS cytology_gynecology_audited IMMEDIATE")
        cursor.execute("SET CONSTRAINTS cytology_gynecology_audited DEFERRED")
    return row


@transaction.atomic
@sensitive_variables()
def record_history(
    *,
    actor,
    case_id,
    evidence,
    preparations,
    other_history=(),
    last_menstrual_period="",
    prior_abnormal_reports="",
    treatment="",
    biopsy="",
    adjunct_tests="",
    reason="",
):
    """Record complete answers and each active part's preparation. Correct with a reason."""
    from cases.services import lock_case_parts
    from custody.material import valid_id

    from .parts import _text

    if not at_read_committed():
        raise ValidationError("Case history requires READ COMMITTED isolation.")
    user = hold_actor(actor) if valid_id(getattr(actor, "pk", None)) else None
    if user is None:
        raise PermissionDenied
    require_accessioner(user)
    if not isinstance(evidence, str) or len(evidence) != 64 or not evidence.isascii():
        _stale()
    # Patient before case, as for moves. Check the link again under the case lock.
    before = _case(user, case_id)
    if before is None or not share_lock(Patient, [before.patient_id]):
        _stale()
    lock_case_parts(actor=user, case_id=case_id)
    case = _case(user, case_id)
    if case is None or case.is_closed or case.patient_id != before.patient_id:
        _stale()
    prior = GynecologyHistory.objects.filter(case_id=case_id).order_by("-number").first()
    parts = _sources(case_id, _methods(prior.preparations) if prior else {})
    if not constant_time_compare(
        evidence, _evidence(user, case, parts, prior.pk if prior else None)
    ):
        _stale()
    values = {
        "last_menstrual_period": _text("last_menstrual_period", last_menstrual_period, TEXT_MAX),
        "prior_abnormal_reports": _text("prior_abnormal_reports", prior_abnormal_reports, TEXT_MAX),
        "treatment": _text("treatment", treatment, TEXT_MAX),
        "biopsy": _text("biopsy", biopsy, TEXT_MAX),
        "adjunct_tests": _text("adjunct_tests", adjunct_tests, TEXT_MAX),
        "other_history": _other_history(other_history),
        "preparations": _preparations(parts, preparations),
    }
    reason = _text("reason", reason, REASON_MAX)
    if prior:
        if not reason:
            raise ValidationError({"reason": "Give the reason for the correction."})
        if all(getattr(prior, name) == value for name, value in values.items()):
            raise ValidationError("The history and preparations are unchanged.", code="unchanged")
    elif reason:
        raise ValidationError({"reason": "A reason applies only to a correction."})
    try:
        return _append(user, case, prior, values, reason)
    except IntegrityError as exc:
        if (
            getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
            == "cytology_gynecology_time"
        ):
            raise ValidationError(
                "The server clock is behind the recorded work. Try again later.", code="time_order"
            ) from None
        raise
