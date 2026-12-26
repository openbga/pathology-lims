"""Changes to requisitions.

Use the case work lock order (cases.services). Hold both people at the laboratory first,
then a contact or reason before the case and its parts, then the issue and its evidence.
Every change of an existing requisition serializes on the case, including contact attempts
and authorization files. Closed cases take only administrative follow-up after signing.
"""

import unicodedata
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actors, scope
from accounts.models import User
from accounts.roles import ROLES, has_role
from attachments.services import attach
from cases import corrections, stages
from cases.models import Case, CaseCorrection
from cases.permissions import require_accessioner
from cases.services import CANCELLED, ISOLATION, lock_case_parts
from cases.status import CANCELLED as CANCELLED_STAGE
from cases.status import is_closed
from clients.models import ClientContact
from core.audit import record_event, snapshot
from core.concurrency import at_read_committed
from core.pdf import UnprintableText, check_printable
from core.signoffs import name_of
from histology.models import Grossing
from jobs.locks import share_lock
from referrals.guards import require_returns

from .models import (
    NOTE_LIMIT,
    REPORT_LIMIT,
    Contact,
    Decision,
    Deficiency,
    DeficiencyReason,
    Method,
    OralRequest,
    Outcome,
    RejectedPart,
    Result,
)
from .selectors import (
    STALE,
    available_contacts,
    check_evidence,
    part_statuses,
    receipt_history,
    with_results,
)
from .status import require_material

NOT_OPEN = "Choose an unresolved deficiency on this case."
NO_CONTACT = "Choose an active contact who serves the ordering organization and site."
NO_CONFIRMATION = "Record the client's confirmation for this deficiency before relabelling."


def _id(name, value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({name: "Choose a record from the list."})
    return value


def _flag(name, value):
    if type(value) is not bool:
        raise ValidationError({name: "Choose yes or no."})
    return value


def _text(name, value, *, required=True, limit=NOTE_LIMIT):
    if not isinstance(value, str) or "\x00" in value:
        raise ValidationError({name: "Enter text."})
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationError({name: "Enter valid text."}) from None
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if required and not value:
        raise ValidationError({name: "This field is required."})
    if len(value) > limit:
        raise ValidationError({name: f"Use at most {limit} characters."})
    return value


def _instant(name, value):
    if not isinstance(value, datetime) or timezone.is_naive(value):
        raise ValidationError({name: "Give a date and time."})
    try:
        value = value.astimezone(UTC)
    except ValueError, OverflowError:
        raise ValidationError({name: "Give a valid date and time."}) from None
    if value > timezone.now():
        raise ValidationError({name: "This time has not come yet."})
    return value


@contextmanager
def _actors(actor, staff_id=None):
    require_accessioner(actor)
    if not at_read_committed():
        raise ValidationError(ISOLATION)
    accounts = [actor]
    if staff_id is not None and staff_id != actor.pk:
        accounts.append(User(pk=_id("staff_id", staff_id)))
    held = {user.pk: user for user in hold_actors(accounts)}
    current = held.get(actor.pk)
    if current is None:
        raise PermissionDenied
    require_accessioner(current)
    with scope(held.values()):
        yield current, held.get(staff_id)


def _lock(actor, case_id, *, follow_up=False):
    case, parts = lock_case_parts(
        actor=actor, case_id=_id("case_id", case_id), open_only=not follow_up, clinical=True
    )
    if case.status == CANCELLED_STAGE:
        raise ValidationError(CANCELLED, code="cancelled")
    require_accessioner(actor)
    return case, parts


def _open_issue(case, deficiency_id):
    issue = (
        Deficiency.objects.filter(
            case_id=case.pk, pk=_id("deficiency_id", deficiency_id), decision__isnull=True
        )
        .select_for_update(of=("self",))
        .first()
    )
    if issue is None:
        raise ValidationError(NOT_OPEN)
    if issue.holding and is_closed(case.status):
        raise ValidationError("A signed case takes only administrative follow-up.")
    return issue


def _oral(case_id, oral_request_id):
    request = (
        OralRequest.objects.select_for_update()
        .filter(case_id=case_id, pk=_id("oral_request_id", oral_request_id))
        .first()
    )
    if request is None:
        raise ValidationError("Choose this case's oral request.")
    return request


def _issue_fields(*, reason_id, reason_revision, note, holding, specimen_failure):
    """The chosen wording, held before an existing case or a new accession's number."""
    _id("reason_id", reason_id)
    _id("reason_revision", reason_revision)
    share_lock(DeficiencyReason, [reason_id])
    reason = DeficiencyReason.objects.filter(
        pk=reason_id, is_active=True, revision=reason_revision
    ).first()
    if reason is None:
        raise ValidationError({"reason_id": "Choose an active reason and review its wording."})
    _flag("holding", holding)
    _flag("specimen_failure", specimen_failure)
    if specimen_failure and not holding:
        raise ValidationError({"holding": "Hold a failed specimen until a decision is recorded."})
    return {
        "reason": reason,
        "reason_name": reason.name,
        "reason_revision": reason.revision,
        "note": _text("note", note),
        "holding": holding,
        "specimen_failure": specimen_failure,
    }


def _raise(actor, case_id, part_id, fields):
    row = Deficiency.objects.create(case_id=case_id, part_id=part_id, raised_by=actor, **fields)
    record_event(actor=actor, action="deficiency.raised", obj=row, after=snapshot(row))
    return row


def _record_oral(actor, case_id, requested_at, reason=""):
    row = OralRequest.objects.create(
        case_id=case_id, requested_at=requested_at, recorded_by=actor, reason=reason
    )
    record_event(
        actor=actor, action="oral_request.recorded", obj=row, after=snapshot(row), reason=reason
    )
    return row


def prepare_intake(*, actor, deficiency, oral_requested_at, part_count):
    """Inside accession_receipt, after the catalog locks. Record on the new rows only."""
    require_accessioner(actor)
    if not at_read_committed():
        raise ValidationError(ISOLATION)
    fields = sequence = None
    if deficiency is not None:
        if not isinstance(deficiency, dict):
            raise ValidationError("Give the deficiency details.")
        details = dict(deficiency)
        sequence = details.pop("part_sequence", None)
        if sequence is not None and _id("part_sequence", sequence) > part_count:
            raise ValidationError({"part_sequence": "Choose a part of this case."})
        if details.keys() != {
            "reason_id",
            "reason_revision",
            "note",
            "holding",
            "specimen_failure",
        }:
            raise ValidationError("Give the deficiency reason, note and hold and specimen choices.")
        fields = _issue_fields(**details)
    if oral_requested_at is not None:
        oral_requested_at = _instant("oral_requested_at", oral_requested_at)

    def record(case, parts):
        if fields:
            _raise(actor, case.pk, parts[sequence - 1].pk if sequence else None, fields)
        if oral_requested_at is not None:
            _record_oral(actor, case.pk, oral_requested_at)

    return record


@transaction.atomic
def raise_deficiency(
    *,
    actor,
    case_id,
    shown,
    reason_id,
    reason_revision,
    note,
    holding,
    specimen_failure,
    part_id=None,
):
    """Raise a case or part issue. Only an administrative follow-up may be nonholding."""
    with _actors(actor) as (current, _):
        fields = _issue_fields(
            reason_id=reason_id,
            reason_revision=reason_revision,
            note=note,
            holding=holding,
            specimen_failure=specimen_failure,
        )
        case, parts = _lock(current, case_id)
        check_evidence(current, shown, case.pk, "raise")
        if part_id is not None:
            if _id("part_id", part_id) not in {part.pk for part in parts}:
                raise ValidationError({"part_id": "Choose a part of this case."})
            require_material(case.pk, [part_id])
        return _raise(current, case.pk, part_id, fields)


@transaction.atomic
def record_oral_request(*, actor, case_id, shown, requested_at, reason):
    """Correct a missed oral request on an open case, preserving the actual request time."""
    with _actors(actor) as (current, _):
        case, _parts = _lock(current, case_id)
        check_evidence(current, shown, case.pk, "oral")
        if OralRequest.objects.filter(case_id=case.pk).exists():
            raise ValidationError("This case already has an oral request.")
        return _record_oral(
            current, case.pk, _instant("requested_at", requested_at), _text("reason", reason)
        )


@sensitive_variables()
@transaction.atomic
def attach_authorization(*, actor, case_id, shown, oral_request_id, files):
    """Attach only to this oral request. The existing attachment service audits each file."""
    with _actors(actor) as (current, _):
        case, _parts = _lock(current, case_id, follow_up=True)
        request = _oral(case.pk, oral_request_id)
        check_evidence(current, shown, case.pk, "authorize", request.pk)
        stored = attach(
            actor=current,
            owner=request,
            files=[replace(item, name=f"authorization.{item.extension}") for item in files or ()],
        )
        if not stored:
            raise ValidationError({"files": "Choose a written authorization to attach."})
        return stored


def _participant(actor, case_id, contact_id):
    """Only after holding the contact, then the case. A change of sites locks the contact."""
    participant = available_contacts(actor, case_id).filter(pk=contact_id).first()
    if participant is None:
        raise ValidationError({"client_contact_id": NO_CONTACT})
    return participant


def _corrected_since(case_id, occurred_at, receipts):
    """Under the case lock, compare the conversation with corrections on the whole case."""
    return (receipts["latest"] is not None and receipts["latest"] > occurred_at) or (
        CaseCorrection.objects.filter(case_id=case_id, recorded_at__gt=occurred_at).exists()
    )


@sensitive_variables()
@transaction.atomic
def record_contact(
    *,
    actor,
    case_id,
    shown,
    staff_id,
    occurred_at,
    method,
    result,
    deficiency_id=None,
    oral_request_id=None,
    client_contact_id=None,
):
    """Record the participants as known now. An attempt is never a confirmation.

    An explicit "now" choice passes occurred_at=None. Keep actual instants for earlier
    contacts, including seconds. Never round up an earlier time to the issue's start.
    """
    _id("staff_id", staff_id)
    with _actors(actor, staff_id) as (current, staff):
        if staff is None or not has_role(staff, *ROLES):
            raise ValidationError({"staff_id": "Choose an active member of the laboratory staff."})
        if (deficiency_id is None) == (oral_request_id is None):
            raise ValidationError("Choose one deficiency or one oral request.")
        if method not in Method.values:
            raise ValidationError({"method": "Choose how the contact was made."})
        if result not in Result.values:
            raise ValidationError({"result": "Choose the result of the contact."})
        if result == Result.ATTEMPTED and client_contact_id is not None:
            raise ValidationError({"client_contact_id": "Leave this blank for an attempt."})
        if result != Result.ATTEMPTED:
            share_lock(ClientContact, [_id("client_contact_id", client_contact_id)])
        case, parts = _lock(current, case_id, follow_up=True)
        if deficiency_id is not None:
            issue = _open_issue(case, deficiency_id)
            check_evidence(current, shown, case.pk, "contact", issue.pk)
            started = issue.raised_at
            if not issue.holding and result == Result.CONFIRMED:
                raise ValidationError({"result": "An administrative issue needs no relabelling."})
        else:
            request = _oral(case.pk, oral_request_id)
            check_evidence(current, shown, case.pk, "solicit", request.pk)
            started = request.requested_at
            if result == Result.CONFIRMED:
                raise ValidationError({"result": "Record a solicitation or an attempt."})
        occurred = timezone.now() if occurred_at is None else _instant("occurred_at", occurred_at)
        if occurred < started:
            raise ValidationError({"occurred_at": "The contact predates the issue or request."})
        receipt_corrections = 0
        if result == Result.CONFIRMED:
            receipts = receipt_history(current, case.pk)
            if _corrected_since(case.pk, occurred, receipts):
                raise ValidationError(
                    {
                        "result": "The case, a part or a received item changed after this contact. "
                        "Record it as Reached the client and ask the client to confirm relabelling "
                        "again."
                    }
                )
            receipt_corrections = receipts["corrections"]
        client = (
            _participant(current, case.pk, client_contact_id)
            if client_contact_id is not None
            else None
        )
        contact = Contact.objects.create(
            deficiency_id=deficiency_id,
            oral_request_id=oral_request_id,
            staff=staff,
            staff_name=name_of(staff),
            client_contact=client,
            client_name=client.name if client else "",
            contact_revision=client.revision if client else None,
            case_revision=case.revision,
            parts_revision=sum(part.revision for part in parts),
            receipt_corrections=receipt_corrections,
            occurred_at=occurred,
            method=method,
            result=result,
            recorded_by=current,
        )
        # Neither participant's name is editable. Only their ids enter the history.
        record_event(
            actor=current, action="requisition.contact", obj=contact, after=snapshot(contact)
        )
        return contact


def _hold_confirmation(case_id, deficiency_id, confirmation_id):
    """Find the directory row from immutable evidence. Hold it before the case."""
    if confirmation_id is None:
        raise ValidationError({"confirmation_id": NO_CONFIRMATION})
    contact_id = (
        Contact.objects.filter(
            pk=_id("confirmation_id", confirmation_id),
            deficiency_id=deficiency_id,
            deficiency__case_id=case_id,
            result=Result.CONFIRMED,
        )
        .values_list("client_contact_id", flat=True)
        .first()
    )
    if contact_id is None:
        raise ValidationError({"confirmation_id": NO_CONFIRMATION})
    share_lock(ClientContact, [contact_id])


def _confirmation(actor, case, parts, issue, confirmation_id):
    receipts = receipt_history(actor, case.pk)
    evidence = (
        Contact.objects.select_for_update()
        .filter(
            pk=confirmation_id,
            deficiency_id=issue.pk,
            result=Result.CONFIRMED,
            occurred_at__gte=issue.raised_at,
            recorded_at__lte=timezone.now(),
            case_revision=case.revision,
            parts_revision=sum(part.revision for part in parts),
            receipt_corrections=receipts["corrections"],
        )
        .first()
    )
    if (
        evidence is None
        or _corrected_since(case.pk, evidence.occurred_at, receipts)
        or not available_contacts(actor, case.pk)
        .filter(pk=evidence.client_contact_id, revision=evidence.contact_revision)
        .exists()
    ):
        raise ValidationError({"confirmation_id": NO_CONFIRMATION})
    return evidence


def _check_rejection(issue, affected, terminal, reviewed_material, cancel):
    require_returns(issue.case_id, part_ids=affected)
    if any(part.diagnosed for part in affected.values()):
        raise ValidationError(
            "Ask the assigned pathologist to revise or remove the diagnosis covering this material."
        )
    affected = with_results(issue.case_id, affected)
    if any(part.has_material for part in affected.values()) and not reviewed_material:
        if any(part.results for part in affected.values()):
            message = "Check which tests have a result before rejection."
        else:
            message = "Review the grossing, blocks and slides before rejection."
        raise ValidationError({"reviewed_material": message})
    remaining = Deficiency.objects.filter(case_id=issue.case_id, decision__isnull=True).exclude(
        pk=issue.pk
    )
    if not terminal:
        remaining = remaining.filter(part_id__in=affected)
    if remaining.exists():
        raise ValidationError("First resolve the other open deficiencies on the affected record.")
    if terminal and not cancel:
        raise ValidationError(
            {"cancel": "Rejecting the last material requires explicit cancellation of the case."}
        )
    if not terminal and any(part.grossed for part in affected.values()):
        # The report keeps this description. Rejection makes its grossing read-only.
        descriptions = Grossing.objects.filter(part_id__in=affected).values_list(
            "part_id", "description"
        )
        try:
            check_printable(
                (affected[pk].designator, unicodedata.normalize("NFC", text))
                for pk, text in descriptions
            )
        except UnprintableText as error:
            raise ValidationError(
                [
                    f"The report cannot print part {letter}'s gross description. "
                    "Have it corrected in Grossing and blocks before rejection."
                    for letter in error.fields
                ]
            ) from None


def _cancel(actor, case, reason):
    """Use the existing cancellation, including its correction and emergency access hooks.

    The decision's signed evidence was verified against this case revision under its
    lock, including the explicit cancellation choice. A patient move advances the revision.
    """
    patient_id = Case.objects.values_list("patient_id", flat=True).get(pk=case.pk)
    shown = corrections.issue(
        actor=actor, form="cancel", case_id=case.pk, revision=case.revision, patient=patient_id
    )
    corrections.cancel_case(actor=actor, case_id=case.pk, shown=shown, reason=reason)


@sensitive_variables()
@transaction.atomic
@stages.follow
def decide(
    *,
    actor,
    case_id,
    shown,
    deficiency_id,
    outcome,
    note,
    condition="",
    disposition="",
    confirmation_id=None,
    reviewed_material=False,
    cancel=False,
):
    """Accept, relabel with the client's confirmation, or reject the affected material.

    Only the report wording is copied into reports. A case issue covers all remaining
    parts. Rejecting them all needs an explicit decision to cancel in the same change.
    """
    with _actors(actor) as (current, _):
        _id("case_id", case_id)
        _id("deficiency_id", deficiency_id)
        _flag("cancel", cancel)
        _flag("reviewed_material", reviewed_material)
        if outcome not in Outcome.values:
            raise ValidationError({"outcome": "Choose a decision."})
        note = _text("note", note)
        if outcome == Outcome.RELABEL:
            _hold_confirmation(case_id, deficiency_id, confirmation_id)
        elif confirmation_id is not None:
            raise ValidationError({"confirmation_id": "Only relabelling uses a confirmation."})
        case, parts = _lock(current, case_id, follow_up=True)
        issue = _open_issue(case, deficiency_id)
        check_evidence(current, shown, case.pk, "decide", issue.pk)
        if not issue.holding and outcome != Outcome.ACCEPT:
            raise ValidationError({"outcome": "Close an administrative follow-up with a note."})
        confirmation = None
        if outcome == Outcome.RELABEL:
            confirmation = _confirmation(current, case, parts, issue, confirmation_id)
        report = issue.specimen_failure or outcome == Outcome.REJECT
        condition = _text("condition", condition, required=report, limit=REPORT_LIMIT)
        disposition = _text("disposition", disposition, required=report, limit=REPORT_LIMIT)
        if not report and (condition or disposition):
            raise ValidationError("Report wording applies only to a failed or rejected specimen.")
        if report:
            # This decision is permanent. Check both values as they will print before
            # the laboratory loses the opportunity to correct an unsupported character.
            try:
                check_printable(
                    [
                        ("condition", unicodedata.normalize("NFC", condition)),
                        ("disposition", unicodedata.normalize("NFC", disposition)),
                    ]
                )
            except UnprintableText as error:
                raise ValidationError(
                    {name: "Remove characters the report cannot print." for name in error.fields}
                ) from None

        available = {
            pk: row for pk, row in part_statuses(current, case.pk).items() if not row.rejected
        }
        affected = {pk: row for pk, row in available.items() if issue.part_id in (None, pk)}
        if not affected:
            raise ValidationError(STALE, code="changed")
        terminal = outcome == Outcome.REJECT and len(affected) == len(available)
        if cancel and not terminal:
            raise ValidationError(
                {"cancel": "Only rejection of all remaining parts cancels a case."}
            )
        if outcome == Outcome.REJECT:
            _check_rejection(issue, affected, terminal, reviewed_material, cancel)
        elif reviewed_material:
            raise ValidationError({"reviewed_material": "Review of material applies to rejection."})
        decision = Decision.objects.create(
            deficiency=issue,
            outcome=outcome,
            note=note,
            parts=[part.designator for part in affected.values()],
            condition=condition,
            disposition=disposition,
            confirmation=confirmation,
            reviewed_material=reviewed_material,
            decided_by=current,
        )
        record_event(
            actor=current,
            action="deficiency.decided",
            obj=decision,
            after=snapshot(decision),
            reason=note,
        )
        if outcome == Outcome.REJECT:
            for part_id in affected:
                rejected = RejectedPart.objects.create(part_id=part_id, decision=decision)
                record_event(
                    actor=current,
                    action="part.rejected",
                    obj=rejected,
                    after=snapshot(rejected),
                    reason=note,
                )
            if terminal:
                _cancel(current, case, note)
        return decision
