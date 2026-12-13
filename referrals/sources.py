"""Retain outside originals before or after signature. Never change an earlier receipt.

Lock the actor and submission, the authorized patient and any new directory choices, then
the case, dispatch, sources, files and report. Withdrawal follows this same order before it
enters the attachment service. A correction to patient identity does not rewrite any file.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor, scope
from accounts.roles import PATIENT_CAPABILITY, require_capability
from attachments import services as attachments
from cases.models import Case
from cases.permissions import require_accessioner
from core.audit import record_event
from core.concurrency import at_read_committed
from custody.material import valid_id
from jobs.locks import share_lock
from patients.models import Patient
from reports.models import Report

from . import directory, dispatch, source_files
from . import dispatch_evidence as evidence
from . import dispatch_selectors as requests
from . import source_selectors as read
from .dispatch_models import REASON_MAX
from .models import Dispatch, Source, SourceLocation, SourceReview, SourceWithdrawal
from .source_models import NUMBER_MAX


def _authorize(user, action):
    if user is None:
        raise PermissionDenied
    require_accessioner(user)
    require_capability(user, PATIENT_CAPABILITY)
    if action == read.WITHDRAW and not attachments.may_withdraw(user):
        raise PermissionDenied


@sensitive_variables()
def _begin(actor, case_id, dispatch_id, source_id, token, action, locations=()):
    if not at_read_committed():
        raise ValidationError("Original reports require READ COMMITTED isolation.")
    if not valid_id(getattr(actor, "pk", None)):
        raise PermissionDenied
    current = hold_actor(actor)
    _authorize(current, action)
    if action != read.UPLOAD and not valid_id(source_id):
        evidence.changed()
    claim = evidence.read(current, action, case_id, dispatch_id, source_id, token)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            [dispatch.SUBMISSION_LOCK, claim.pk.int % (2**31)],
        )
    try:
        subject = requests._case(current, case_id)
    except Case.DoesNotExist:
        evidence.changed()
    share_lock(Patient, [subject.patient_id])
    model = {read.UPLOAD: Source, read.WITHDRAW: SourceWithdrawal, read.REVIEW: SourceReview}[
        action
    ]
    prior = model.objects.filter(submission_id=claim.pk, actor=current).first()
    if action == read.UPLOAD and not prior:
        directory.hold_revisions(current, locations)
    case = dispatch._lock_case(current, subject)
    try:
        request = requests._request(case, dispatch_id, lock=True)
    except Dispatch.DoesNotExist:
        evidence.changed()
    state = read._state(case, request, lock=True)
    Report.objects.select_for_update().filter(case_id=case_id).exists()
    _authorize(current, action)
    if (
        not state.active
        or not requests.reportable().filter(pk=request.pk).exists()
        or requests._context(requests._case(current, case_id)) != requests._context(case)
        or (source_id and source_id not in state.attachments)
    ):
        evidence.changed()
    facts = dict(
        actor=current,
        submission_id=claim.pk,
        case_revision=case.revision,
        patient_id=case.patient_id,
        patient_revision=case.patient__revision,
        move_id=state.move_id,
        target_id=case.target_id,
        dispatch_revision_id=state.revision_id,
    )
    if prior:
        if (
            any(getattr(prior, key) != value for key, value in facts.items())
            or (source_id and prior.source_id != source_id)
            or (action == read.UPLOAD and prior != state.latest)
            or (action == read.REVIEW and source_id != state.latest.pk)
        ):
            evidence.changed()
    else:
        labs = directory.offered(current) if action == read.UPLOAD else ()
        if claim.reading != state.reading(case, labs):
            evidence.changed()
    return state, facts, prior


def _audit(record, action, case_id, dispatch_id, source):
    record_event(
        actor=record.actor,
        action=f"referrals.{action}",
        obj=record,
        after={
            "case": case_id,
            "dispatch": dispatch_id,
            "source": source.pk,
            "sequence": source.sequence,
        },
    )


def _reason(value):
    if isinstance(value, str):
        value = value.replace("\r\n", "\n").replace("\r", "\n")
    return dispatch._text("reason", value, REASON_MAX).strip()


@sensitive_variables()
@transaction.atomic
def upload(
    *,
    actor,
    case_id,
    dispatch_id,
    token,
    report_number,
    laboratory_revision_ids,
    upload,
    reason="",
    patient_confirmed=False,
):
    """Use a raw UploadedFile. The browser name is never trusted, kept or repeated."""
    source_files.discard_names(upload)
    state, facts, prior = _begin(
        actor, case_id, dispatch_id, None, token, read.UPLOAD, laboratory_revision_ids
    )
    number = dispatch._text("report_number", report_number, NUMBER_MAX)
    item = source_files.inspect(upload)
    if type(patient_confirmed) is not bool:
        evidence.changed()
    if prior:
        if (
            prior.reason != (_reason(reason) if prior.sequence > 1 else reason)
            or patient_confirmed != prior.patient_confirmed
            or not isinstance(laboratory_revision_ids, (list, tuple))
            or not all(map(valid_id, laboratory_revision_ids))
            or list(prior.locations.values_list("laboratory_revision_id", flat=True))
            != list(laboratory_revision_ids)
            or not read._verified().filter(pk=prior.pk, report_number=number).exists()
            or not source_files.files()
            .filter(owner_id=str(prior.pk), withdrawn_at=None, sha256=item.sha256)
            .exists()
        ):
            evidence.changed()
        return prior
    if patient_confirmed != state.patient_changed:
        raise ValidationError(
            {"patient_confirmed": "Review the patient on this case and the original."}
        )
    if state.latest:
        reason = _reason(reason)
    elif reason != "":
        raise ValidationError({"reason": "Give a correction reason only for a replacement."})
    source = Source.objects.create(
        dispatch_id=dispatch_id,
        sequence=state.latest.sequence + 1 if state.latest else 1,
        report_number=number,
        location_count=len(laboratory_revision_ids),
        patient_confirmed=patient_confirmed,
        reason=reason,
        **facts,
    )
    SourceLocation.objects.bulk_create(
        SourceLocation(source=source, position=position, laboratory_revision_id=pk)
        for position, pk in enumerate(laboratory_revision_ids, 1)
    )
    if state.latest:
        # Compare numbers and location sets inside PostgreSQL. No prior number is read out.
        with connection.cursor() as cursor:
            cursor.execute("SELECT referrals_distinct_original(%s, %s)", [source.pk, item.sha256])
            if not cursor.fetchone()[0]:
                raise ValidationError(
                    {"upload": "Check this replacement against the original and its history."}
                )
    attachments.attach(actor=source.actor, owner=source, files=[item])
    _audit(source, read.UPLOAD, case_id, dispatch_id, source)
    # Receipt is an action, not permission to reveal the number in the success response.
    del source.report_number
    return source


@sensitive_variables()
@transaction.atomic
def review(*, actor, case_id, dispatch_id, source_id, token, reason):
    """Explicitly confirm this original against a case's current patient after a move."""
    state, facts, prior = _begin(actor, case_id, dispatch_id, source_id, token, read.REVIEW)
    reason = _reason(reason)
    source = state.latest
    if (
        source.pk != source_id
        or state.attachments[source_id].is_withdrawn
        or not read._verified().filter(pk=source_id).exists()
    ):
        evidence.changed()
    if prior:
        if reason != prior.reason:
            evidence.changed()
        return prior
    if source.move_id == state.move_id or source.reviews.filter(move_id=state.move_id).exists():
        evidence.changed()
    entry = SourceReview.objects.create(source=source, reason=reason, **facts)
    _audit(entry, read.REVIEW, case_id, dispatch_id, source)
    return entry


@sensitive_variables()
@transaction.atomic
def withdraw(*, actor, case_id, dispatch_id, source_id, token, reason):
    """A supervisor can withdraw any active original, preserving earlier signatures."""
    state, facts, prior = _begin(actor, case_id, dispatch_id, source_id, token, read.WITHDRAW)
    reason = _reason(reason)
    file = state.attachments[source_id]
    if prior:
        if reason != file.withdrawal_reason:
            evidence.changed()
        return prior
    if file.is_withdrawn:
        evidence.changed()
    source = next(s for s in state.sources if s.pk == source_id)
    decision = SourceWithdrawal.objects.create(source=source, **facts)
    with scope([decision.actor]):
        attachments.withdraw_attachment(
            actor=decision.actor, attachment_id=file.pk, reason=reason, shown=decision
        )
    _audit(decision, read.WITHDRAW, case_id, dispatch_id, source)
    return decision
