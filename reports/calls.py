"""Record one finding or one successful exchange. Nothing here sends or signs a report."""

from datetime import UTC, datetime

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from cases.models import Case
from cases.selectors import readable_cases
from cases.services import lock_case_parts
from clients.models import Client, ClientContact, ClientSite, Clinician, ClinicianAffiliation
from core.audit import record_event
from core.signoffs import name_of
from jobs.locks import share_lock
from patients.models import Patient

from . import delivery
from .call_models import (
    FINDING_LIMIT,
    MESSAGE_LIMIT,
    REASON_LIMIT,
    CallEntry,
    CallKind,
    CallMethod,
)
from .call_selectors import (
    STALE,
    available_affiliations,
    available_contacts,
    call_review,
    check_seen,
    logged,
    require_some_log,
)
from .content import iso_instant
from .rules import checked_text

ACTIONS = {
    CallKind.RAISED: "case.finding_raised",
    CallKind.RETRACTED: "case.finding_retracted",
    CallKind.RECORDED: "case.call_recorded",
    CallKind.CORRECTED: "case.call_corrected",
    CallKind.VOIDED: "case.call_voided",
}
WRONG_RESULT = "Choose the latest result of a test on this case that has no current flag."
WRONG_RECIPIENT = "Choose one active clinician or contact serving this organization and site."


def _people(actor, speaker_id=None):
    return delivery._held_people(
        actor, speaker_id, authorize=require_some_log, field="speaker_id", stale=STALE
    )


def _now():
    return delivery._now()


def _hold_order(user, case_id, contact_id, affiliation_id):
    """Account gates are held. A move takes the patient before the case too."""
    cases = logged(user, readable_cases(user))
    route = cases.values_list("patient_id", "client_id", "site_id").get(pk=case_id)
    patient_id, client_id, site_id = route
    share_lock(Patient, [patient_id])
    share_lock(Client, [client_id])
    share_lock(ClientSite, [site_id])
    if contact_id is not None:
        delivery._id(contact_id, "contact_id")
        if not available_contacts(user, case_id).filter(pk=contact_id).exists():
            raise ValidationError({"contact_id": WRONG_RECIPIENT})
        share_lock(ClientContact, [contact_id])
    if affiliation_id is not None:
        delivery._id(affiliation_id, "affiliation_id")
        clinician_id = (
            available_affiliations(user, case_id)
            .filter(pk=affiliation_id)
            .values_list("clinician_id", flat=True)
            .first()
        )
        if clinician_id is None:
            raise ValidationError({"affiliation_id": WRONG_RECIPIENT})
        share_lock(Clinician, [clinician_id])
        share_lock(ClinicianAffiliation, [affiliation_id])
    return route


@sensitive_variables()
def _locked(user, case_id, action, seen, target=None, *, contact_id=None, affiliation_id=None):
    delivery._id(case_id, "case_id")
    route = _hold_order(user, case_id, contact_id, affiliation_id)
    lock_case_parts(actor=user, case_id=case_id, part_ids=[], open_only=False, clinical=True)
    # Every assignment, move, cancellation and issue takes this case lock. The
    # new reading must match the page, including a change made and undone.
    review = call_review(user, case_id, action, target)
    case = review.case
    if route != (case["patient_id"], case["client_id"], case["site_id"]):
        raise ValidationError(STALE, code="changed")
    check_seen(seen, review.seen)
    now = _now()
    if any(
        at and now < at for at in (case["received_at"], case["signed_at"], review.last_recorded_at)
    ):
        raise ValidationError(
            "The clock is earlier than receipt, the latest issue or the last call log entry. "
            "Try again later.",
            code="clock",
        )
    return review, now


@sensitive_variables()
def _append(user, review, now, kind, *, reason="", **facts):
    case = review.case
    prior = review.prior
    if prior:
        reason = checked_text(reason, "reason", REASON_LIMIT)
    elif reason != "":
        raise ValidationError({"reason": "Give a reason only when changing an entry."})
    entry = CallEntry.objects.create(
        case_id=case["pk"],
        sequence=review.next_sequence,
        patient_id=case["patient_id"],
        client_id=case["client_id"],
        site_id=case["site_id"],
        boundary_id=case["boundary_id"],
        assignment_id=case["assignment_id"],
        latest_issue_id=case["latest_issue_id"],
        recorded_by=user,
        recorded_by_name=name_of(user),
        recorded_at=now,
        kind=kind,
        supersedes_id=prior["pk"] if prior else None,
        first_sequence=prior["first_sequence"] if prior else review.next_sequence,
        first_recorded_at=prior["first_recorded_at"] if prior else now,
        first_received_at=prior["first_received_at"] if prior else case["received_at"],
        reason=reason,
        **facts,
    )
    # Narrative and reasons follow the case history rule. No names or routes.
    after = {"entry": entry.pk, "supersedes": entry.supersedes_id}
    if entry.description:
        after["description"] = entry.description
    if entry.clinical_result_id:
        after["clinical_result"] = entry.clinical_result_id
    if entry.finding_id:
        after["finding"] = entry.finding_id
    if entry.occurred_at:
        after.update(
            speaker=entry.speaker_id,
            affiliation=entry.affiliation_id,
            clinician=entry.clinician_id,
            contact=entry.contact_id,
            method=entry.method,
            occurred_at=iso_instant(entry.occurred_at),
            message=entry.message,
            read_back=entry.read_back,
        )
    record_event(
        actor=user, action=ACTIONS[kind], obj=Case(pk=entry.case_id), after=after, reason=reason
    )
    return entry


@sensitive_variables()
@transaction.atomic
def raise_finding(*, actor, case_id, description, seen):
    with _people(actor) as (current, _):
        review, now = _locked(current, case_id, "raise", seen)
        description = checked_text(description, "description", FINDING_LIMIT)
        return _append(current, review, now, CallKind.RAISED, description=description)


@sensitive_variables()
@transaction.atomic
def flag_result(*, actor, case_id, result_id, seen):
    """Flag the latest result of an ordered clinical test, reviewed or not. The flag names the
    test and the specimen, never what the result says."""
    with _people(actor) as (current, _):
        review, now = _locked(current, case_id, "flag", seen)
        chosen = next((row for row in review.results if row["pk"] == result_id), None)
        if chosen is None:
            raise ValidationError({"result_id": WRONG_RESULT})
        return _append(
            current,
            review,
            now,
            CallKind.RAISED,
            description=chosen["description"],
            clinical_result_id=chosen["pk"],
        )


@sensitive_variables()
@transaction.atomic
def retract_finding(*, actor, case_id, finding_id, reason, seen):
    with _people(actor) as (current, _):
        review, now = _locked(current, case_id, "retract", seen, finding_id)
        return _append(current, review, now, CallKind.RETRACTED, reason=reason)


@sensitive_variables()
def _recipient(user, case, affiliation_id, contact_id):
    case_id = case["pk"]
    if contact_id is not None:
        contact = available_contacts(user, case_id).get(pk=contact_id)
        return {
            "contact_id": contact.pk,
            "recipient_name": contact.name,
            "recipient_revision": contact.revision,
            "recipient_site_id": case["site_id"] if contact.sites.exists() else None,
        }
    link = available_affiliations(user, case_id).get(pk=affiliation_id)
    return {
        "affiliation_id": link.pk,
        "affiliation_revision": link.revision,
        "clinician_id": link.clinician_id,
        "recipient_name": link.clinician.display_name,
        "recipient_revision": link.clinician.revision,
        "recipient_site_id": link.site_id,
    }


def _actual_time(value, review, finding_id, now):
    if not isinstance(value, datetime) or timezone.is_naive(value):
        raise ValidationError({"occurred_at": "Give a date and time."})
    try:
        actual = value.astimezone(UTC)
        if actual.astimezone(value.tzinfo).replace(tzinfo=None) != value.replace(tzinfo=None):
            raise ValueError
    except ValueError, OverflowError:
        raise ValidationError({"occurred_at": "Give a valid date and time."}) from None
    start = review.case["received_at"]
    end = now
    if finding_id is not None:
        delivery._id(finding_id, "finding_id")
    if prior := review.prior:
        if finding_id != prior["finding_id"]:
            raise ValidationError(
                "To change the linked finding, void this entry and record it again."
            )
        start = max(start, prior["first_received_at"])
        end = prior["first_recorded_at"]
        flagged = prior["finding_time"]
    elif finding_id is not None:
        flagged = next(
            (row["recorded_at"] for row in review.findings if row["pk"] == finding_id), None
        )
        if flagged is None:
            raise ValidationError({"finding_id": "Choose a current finding on this case."})
    else:
        flagged = None
    if flagged and actual < flagged:
        raise ValidationError({"occurred_at": "Choose a time at or after the finding was flagged."})
    if not start <= actual <= end:
        message = (
            "Choose a time from receipt through the initial recording."
            if prior
            else "Choose a time from receipt through now."
        )
        raise ValidationError({"occurred_at": message})
    return actual


@sensitive_variables()
@transaction.atomic
def record_call(
    *,
    actor,
    case_id,
    finding_id,
    speaker_id,
    method,
    occurred_at,
    message,
    read_back,
    seen,
    affiliation_id=None,
    contact_id=None,
    supersedes_id=None,
    reason="",
):
    """Record an ordinary or explicitly linked conversation, or correct the current one."""
    with _people(actor, speaker_id) as (current, speaker):
        delivery._id(speaker_id, "speaker_id")
        if (contact_id is None) == (affiliation_id is None):
            raise ValidationError(WRONG_RECIPIENT)
        review, now = _locked(
            current,
            case_id,
            "correct" if supersedes_id is not None else "record",
            seen,
            supersedes_id,
            contact_id=contact_id,
            affiliation_id=affiliation_id,
        )
        if not isinstance(method, str) or method not in CallMethod.values:
            raise ValidationError({"method": "Choose Phone or In person."})
        if type(read_back) is not bool:
            raise ValidationError({"read_back": "Choose whether the recipient read it back."})
        facts = {
            "speaker_id": speaker.pk,
            "speaker_name": name_of(speaker),
            "speaker_has_name": bool(speaker.get_full_name()),
            "method": method,
            "occurred_at": _actual_time(occurred_at, review, finding_id, now),
            "message": checked_text(message, "message", MESSAGE_LIMIT),
            "read_back": read_back,
            **_recipient(current, review.case, affiliation_id, contact_id),
        }
        prior = review.prior
        # A name can change without changing the person. Directory revisions
        # and site coverage alone are evidence of eligibility, not corrections.
        if prior and all(
            prior[key] == value
            for key, value in facts.items()
            if key not in ("recipient_revision", "affiliation_revision", "recipient_site_id")
        ):
            raise ValidationError("Change a communication detail before recording a correction.")
        return _append(
            current,
            review,
            now,
            CallKind.CORRECTED if prior else CallKind.RECORDED,
            reason=reason,
            finding_id=finding_id,
            **facts,
        )


@sensitive_variables()
@transaction.atomic
def void_call(*, actor, case_id, supersedes_id, reason, seen):
    """A void needs no live sender or recipient. The earlier entry is kept as written."""
    with _people(actor) as (current, _):
        review, now = _locked(current, case_id, "void", seen, supersedes_id)
        return _append(
            current,
            review,
            now,
            CallKind.VOIDED,
            reason=reason,
            finding_id=review.prior["finding_id"],
        )
