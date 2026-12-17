"""Private, append-only relationships between an open case and an earlier local case."""

from dataclasses import dataclass

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.acting import holding
from cases.selectors import open_cases, readable_cases
from catalog.models import CaseKind, CaseType
from core import reveal_confirmation
from core.audit import record_event
from core.concurrency import at_read_committed
from core.patient_information import may_view
from core.request_logging import current_request_id
from jobs.locks import share_lock
from patients.merging import linked_patient_ids
from patients.models import Patient

from .models import MAX_REASON, Assignment, PreviousCaseRelation, RelationAction
from .permissions import can_take
from .previous_cases import (
    CasePeer,
    assigned_case_peer,
    assigned_to,
    peer_rows,
    previous_peers,
    reviewed_peers,
    unchanged_peers,
)

LINKED = "previous_case.linked"
WITHDRAWN = "previous_case.withdrawn"
NOT_ALLOWED = (
    "Only the case’s current pathologist with Can view patient information may change links."
)
NOT_OFFERED = "Choose an earlier histology or cytology case of this patient."
CHANGED = "The cases or their link changed. Review them before trying again."
REASON_HELP = "The reason stays in link history. Leave out the patient's name and identifiers."
KINDS = (CaseKind.SURGICAL, CaseKind.GYN_CYTOLOGY, CaseKind.NONGYN_CYTOLOGY)
SALT = "signout.previous_case.relation"
MAX_AGE = 60 * 60


@dataclass(frozen=True)
class RelationReading:
    case: CasePeer
    prior: CasePeer
    family: tuple
    previous: object
    action: str


def can_relate(reader):
    return reader is not None and can_take(reader) and may_view(reader)


def _peak(case, prior):
    return (
        PreviousCaseRelation.objects.filter(
            case_id=case.pk, prior_id=prior.pk, successor__isnull=True
        )
        .values("pk", "action", "case_move_id", "prior_move_id", "recorded_at")
        .first()
    )


def _active(head, case, prior):
    return (
        head is not None
        and head["action"] == RelationAction.LINK
        and head["case_move_id"] == case.move_id
        and head["prior_move_id"] == prior.move_id
    )


def _ids(case_id, prior_id):
    if not all(type(value) is int and 1 <= value <= 2**63 - 1 for value in (case_id, prior_id)):
        raise ValidationError(NOT_OFFERED)
    if case_id == prior_id:
        raise ValidationError(NOT_OFFERED)


def read_relation(reader, case_id, prior_id):
    """The exact case pair, current action and patient lineage offered by this reading."""
    if not can_relate(reader):
        raise PermissionDenied(NOT_ALLOWED)
    _ids(case_id, prior_id)
    row = peer_rows(open_cases(reader).filter(pk=case_id)).first()
    if row is None:
        raise ValidationError(NOT_OFFERED)
    case = CasePeer(*row)
    if not assigned_to(reader, case_id):
        raise PermissionDenied(NOT_ALLOWED)
    family = linked_patient_ids(reader, case.patient_id)
    row = peer_rows(previous_peers(reader, case, family).filter(pk=prior_id)).first()
    if row is None:
        raise ValidationError(NOT_OFFERED)
    prior = CasePeer(*row)
    head = _peak(case, prior)
    if _active(head, case, prior):
        action = RelationAction.WITHDRAW
    elif case.case_kind in KINDS and prior.case_kind in KINDS:
        action = RelationAction.LINK
    else:
        raise ValidationError(NOT_OFFERED)
    return RelationReading(case, prior, family, head, action)


def relation_actions(reader, history):
    """The actions beside eligible prior cases, using one query for all current link heads."""
    if not can_relate(reader):
        return {}
    prior = {item.case.pk: item.case for item in history.rows}
    heads = {
        row["prior_id"]: row
        for row in PreviousCaseRelation.objects.filter(
            case_id=history.anchor.pk, prior_id__in=prior, successor__isnull=True
        ).values("prior_id", "action", "case_move_id", "prior_move_id")
    }
    actions = {}
    for pk, peer in prior.items():
        if _active(heads.get(pk), history.anchor, peer):
            actions[pk] = RelationAction.WITHDRAW
        elif history.anchor.case_kind in KINDS and peer.case_kind in KINDS:
            actions[pk] = RelationAction.LINK
    return actions


def pair_link_index(reader, reading):
    """The comparison's own history, when it has entries for the current patient assignment."""
    head = reading.previous
    if head is None or (head["case_move_id"], head["prior_move_id"]) != (
        reading.case.move_id,
        reading.prior.move_id,
    ):
        return None
    return reviewed_peers(reader, reading.case, reading.family, (reading.prior,), recorded=True)


def _digest(reader, reading):
    state = (
        reader.pk,
        reading.case.binding,
        reading.prior.binding,
        reading.family,
        reading.action,
        reading.previous["pk"] if reading.previous else None,
    )
    return salted_hmac(SALT, repr(state), algorithm="sha256").hexdigest()


def evidence(reader, reading):
    return signing.dumps(_digest(reader, reading), salt=SALT)


def _issued(seen):
    if not isinstance(seen, str) or len(seen) > 200:
        raise ValidationError(CHANGED)
    try:
        value = signing.loads(seen, salt=SALT, max_age=MAX_AGE)
    except signing.BadSignature:
        raise ValidationError(CHANGED) from None
    if not isinstance(value, str):
        raise ValidationError(CHANGED)
    return value


def _agree(reader, reading, seen):
    if not constant_time_compare(_issued(seen), _digest(reader, reading)):
        raise ValidationError(CHANGED)


@sensitive_variables()
@transaction.atomic
def change_relation(*, actor, case_id, prior_id, action, reason, seen):
    """Record the reviewed action under actor, patient, case type and case locks."""
    if not at_read_committed():
        raise RuntimeError("Previous-case links require READ COMMITTED.")
    reason = reason.strip() if isinstance(reason, str) else ""
    if not reason or len(reason) > MAX_REASON or "\0" in reason:
        raise ValidationError({"reason": f"Give a reason of up to {MAX_REASON} characters."})
    _issued(seen)
    with holding(actor) as current:
        before = read_relation(current, case_id, prior_id)
        _agree(current, before, seen)
        if action != before.action:
            raise ValidationError(CHANGED)
        patient_ids = {before.family[0], before.case.patient_id, before.prior.patient_id}
        list(
            Patient.objects.filter(pk__in=patient_ids)
            .order_by("pk")
            .select_for_update()
            .values_list("pk", flat=True)
        )
        share_lock(CaseType, (before.case.case_type_id, before.prior.case_type_id))
        list(
            readable_cases(current)
            .filter(pk__in=(case_id, prior_id))
            .order_by("pk")
            .select_for_update()
        )
        try:
            locked = read_relation(current, case_id, prior_id)
        except ValidationError as exc:
            raise ValidationError(CHANGED) from exc
        _agree(current, locked, seen)
        with connection.cursor() as cursor:
            cursor.execute("SELECT clock_timestamp()")
            recorded_at = cursor.fetchone()[0]
        if locked.previous and recorded_at < locked.previous["recorded_at"]:
            raise ValidationError("The server clock is earlier than the last link change.")
        made = PreviousCaseRelation.objects.create(
            case_id=case_id,
            prior_id=prior_id,
            case_patient_id=locked.case.patient_id,
            prior_patient_id=locked.prior.patient_id,
            case_move_id=locked.case.move_id,
            prior_move_id=locked.prior.move_id,
            previous_id=locked.previous["pk"] if locked.previous else None,
            action=action,
            reason=reason,
            recorded_by=current,
            recorded_at=recorded_at,
            request_ref=current_request_id(),
        )
        record_event(
            actor=current,
            action=LINKED if action == RelationAction.LINK else WITHDRAWN,
            obj=made,
            after={"case": case_id, "prior_case": prior_id},
        )
        return made.pk


def recorded_link_index(reader, case_id):
    """The authorized case's recorded pairs, with both subjects' current identity assignment."""
    if not can_relate(reader):
        return None
    anchor = assigned_case_peer(reader, case_id, include_signed=True)
    if anchor is None:
        return None
    recorded = set(
        PreviousCaseRelation.objects.filter(
            case_id=case_id,
            case_move_id=anchor.move_id,
        ).values_list("prior_id", "prior_move_id")
    )
    if not recorded:
        return None
    family = linked_patient_ids(reader, anchor.patient_id)
    eligible = (
        previous_peers(reader, anchor, family)
        .filter(pk__in={pk for pk, _move in recorded})
        .order_by("-received_at", "-pk")
    )
    peers = [CasePeer(*row) for row in peer_rows(eligible)]
    current = [peer for peer in peers if (peer.pk, peer.move_id) in recorded]
    return reviewed_peers(reader, anchor, family, current, recorded=True) if current else None


@sensitive_variables()
def recorded_link_events(request, reader, snapshot):
    """Read private history after confirmation, for the same assigned case and prior identities."""
    with transaction.atomic(), holding(reader) as current:
        if not can_relate(current):
            return (), False
        anchor = snapshot.anchor
        assignment = Assignment.objects.filter(
            case_id=OuterRef("pk"), pathologist_id=current.pk, replaced_by__isnull=True
        )
        still_mine = unchanged_peers(current, anchor).filter(Exists(assignment))
        earlier = [item.case for item in snapshot.rows]
        matched = unchanged_peers(current, *earlier)
        subjects = Q(
            *(Q(prior_id=peer.pk, prior_move_id=peer.move_id) for peer in earlier), _connector=Q.OR
        )
        rows = PreviousCaseRelation.objects.filter(
            Exists(still_mine),
            subjects,
            case_id=anchor.pk,
            case_move_id=anchor.move_id,
            prior_id__in=matched,
        )
        if not rows.exists():
            return (), False
        if not reveal_confirmation.may_reveal(request):
            return (), True
        return list(
            rows.order_by("pk").values_list(
                "pk",
                "prior_id",
                "case_patient_id",
                "action",
                "recorded_at",
                "recorded_by__username",
                "reason",
            )
        ), False
