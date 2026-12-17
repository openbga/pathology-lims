"""Project send-out history without opening a report number or loading any PDF.

The history belongs in the dispatch page's one_reading. A number reveal, like a download,
decides afresh in a transaction with the account, attachment and reveal rule held.
"""

from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import BooleanField, Func, Prefetch
from django.views.decorators.debug import sensitive_variables

from accounts.acting import holding
from accounts.roles import PATIENT_CAPABILITY, require_capability
from attachments.models import Attachment
from attachments.services import downloadable_attachment, may_withdraw
from cases.models import Case, CaseCorrection, CorrectionKind
from cases.permissions import can_accession
from cases.selectors import case_records
from cases.services import lock_case_parts
from core import access, reveal_confirmation
from core.concurrency import at_read_committed
from core.models import AccessKind
from core.patient_information import may_view
from core.signoffs import name_of
from custody.material import valid_id
from jobs.locks import share_lock

from . import directory
from . import dispatch_evidence as evidence
from . import dispatch_selectors as dispatch
from .models import (
    Dispatch,
    DispatchAction,
    LaboratoryRevision,
    Source,
    SourceLocation,
    SourceReview,
)
from .source_files import files

UPLOAD = "source"
REVIEW = "source_review"
WITHDRAW = "source_withdrawal"


@dataclass(frozen=True)
class Place:
    pk: int
    code: str
    name: str
    address: str


@dataclass(frozen=True)
class Review:
    actor: str
    recorded_at: datetime
    reason: str


@dataclass(frozen=True)
class Row:
    pk: int
    sequence: int
    current: bool
    actor: str
    recorded_at: datetime
    reason: str
    locations: tuple[Place, ...]
    withdrawn_at: datetime | None
    withdrawn_by: str
    withdrawal_reason: str
    needs_review: bool
    reviews: tuple[Review, ...]
    can_read: bool
    attachment_id: int | None
    review_token: str
    withdraw_token: str


@dataclass(frozen=True)
class History:
    rows: tuple[Row, ...]
    can_upload: bool
    token: str
    laboratories: tuple[LaboratoryRevision, ...]
    patient_changed: bool


@dataclass(frozen=True)
class _State:
    revision_id: int
    active: bool
    move_id: int | None
    patient_changed: bool
    sources: tuple[Source, ...]
    attachments: dict[int, Attachment]

    @property
    def latest(self):
        return self.sources[0] if self.sources else None

    def needs_review(self, case, source):
        if (source.patient_id, source.move_id) == (case.patient_id, self.move_id):
            return False
        return not any(
            r.patient_id == case.patient_id and r.move_id == self.move_id
            for r in source.reviews.all()
        )

    def reading(self, case, laboratories=()):
        return evidence.digest(
            dispatch._context(case),
            self.revision_id,
            self.move_id,
            [(a.pk, a.is_withdrawn) for a in self.attachments.values()],
            [(s.pk, [r.pk for r in s.reviews.all()]) for s in self.sources],
            [r.pk for r in laboratories],
        )


def _state(case, request, *, lock=False, reporting=False):
    """After scoping the case and dispatch. Hold source rows before the files in a change."""
    move = (
        CaseCorrection.objects.filter(case_id=case.pk, kind=CorrectionKind.MOVE)
        .order_by("-sequence")
        .values_list("pk", flat=True)
        .first()
    )
    revisions = request.revisions.order_by("sequence").values_list("pk", "action", "patient_id")
    first, *later = revisions
    revision_id, action, _ = later[-1] if later else first
    reviews = SourceReview.objects.order_by("pk")
    sources = request.sources.order_by("-sequence")
    attachments = files()
    if reporting:
        # A signing decision needs immutable keys, never the private reasons or actors.
        reviews = reviews.only("source_id")
        sources = sources.only("dispatch_id", "sequence", "recorded_at", "target_id", "move_id")
        attachments = attachments.only("owner_id", "withdrawn_at")
    else:
        names = ("actor__first_name", "actor__last_name", "actor__username")
        reviews = reviews.select_related("actor").only(
            "source_id", "move_id", "patient_id", "recorded_at", "reason", *names
        )
        sources = sources.select_related("actor").only(
            "dispatch_id",
            "sequence",
            "recorded_at",
            "reason",
            "patient_id",
            "move_id",
            "target_id",
            "dispatch_revision_id",
            "case_revision",
            "patient_revision",
            "patient_confirmed",
            "submission_id",
            *names,
        )
        attachments = attachments.select_related("withdrawn_by").only(
            "owner_id",
            "withdrawn_at",
            "withdrawal_reason",
            "withdrawn_by__first_name",
            "withdrawn_by__last_name",
            "withdrawn_by__username",
        )
    sources = sources.prefetch_related(Prefetch("reviews", queryset=reviews))
    if lock:
        sources = sources.select_for_update(of=("self",))
    saved = tuple(sources)
    attachments = attachments.filter(owner_id__in=[str(s.pk) for s in saved])
    if lock:
        attachments = attachments.select_for_update(of=("self",))
    by_source = {int(a.owner_id): a for a in attachments}
    if len(by_source) != len(saved):
        raise Attachment.DoesNotExist
    return _State(
        revision_id,
        not case.cancelled_at and action not in (DispatchAction.CANCELLED, DispatchAction.VOIDED),
        move,
        first[2] != case.patient_id or bool(saved and saved[0].move_id != move),
        saved,
        by_source,
    )


def _locations(sources):
    result = {}
    rows = SourceLocation.objects.filter(source__in=sources).values_list(
        "source_id",
        "laboratory_revision_id",
        "laboratory_revision__code",
        "laboratory_revision__name",
        "laboratory_revision__address",
    )
    for key, *location in rows:
        result.setdefault(key, []).append(Place(*location))
    return result


def history(user, case_id, dispatch_id):
    user = dispatch._reader(user)
    case = dispatch._case(user, case_id, records=True)
    request = dispatch._request(case, dispatch_id)
    state = _state(case, request)
    viewing = may_view(user)
    supervisor = viewing and may_withdraw(user)
    intake = viewing and can_accession(user) and state.active
    laboratories = tuple(directory.offered(user)) if intake else ()
    places = _locations(state.sources)
    reading = state.reading(case)

    def token(action, source):
        return evidence.issue(
            user, action, case_id, reading, dispatch_id=dispatch_id, line_id=source.pk
        )

    rows = []
    for source in state.sources:
        file = state.attachments[source.pk]
        current = source == state.latest
        active = state.active and not file.is_withdrawn
        needs_review = current and active and state.needs_review(case, source)
        allowed = viewing and (not file.is_withdrawn or supervisor)
        rows.append(
            Row(
                source.pk,
                source.sequence,
                current,
                name_of(source.actor),
                source.recorded_at,
                source.reason,
                tuple(places[source.pk]),
                file.withdrawn_at,
                name_of(file.withdrawn_by) if file.withdrawn_by_id else "",
                file.withdrawal_reason,
                needs_review,
                tuple(
                    Review(name_of(r.actor), r.recorded_at, r.reason) for r in source.reviews.all()
                ),
                allowed,
                file.pk if allowed else None,
                token(REVIEW, source) if needs_review and intake else "",
                token(WITHDRAW, source) if active and supervisor else "",
            )
        )
    upload_token = ""
    if laboratories:
        upload_token = evidence.issue(
            user, UPLOAD, case_id, state.reading(case, laboratories), dispatch_id=dispatch_id
        )
    return History(tuple(rows), intake, upload_token, laboratories, state.patient_changed)


@sensitive_variables()
@transaction.atomic
def reveal_number(request, case_id, dispatch_id, source_id):
    """One protected value. Return None to ask for confirmation before reading it."""
    with holding(request.user) as user:
        if user is None or access.request_account(request) != user:
            raise PermissionDenied
        require_capability(user, PATIENT_CAPABILITY)
        if not all(map(valid_id, (case_id, dispatch_id, source_id))):
            raise Source.DoesNotExist
        source = (
            Source.objects.filter(
                dispatch__case_id__in=case_records(user),
                dispatch__case_id=case_id,
                dispatch_id=dispatch_id,
            )
            .only("patient_id")
            .get(pk=source_id)
        )
        file_id = files().values_list("pk", flat=True).get(owner_id=str(source.pk))
        share_lock(Attachment, [file_id])
        downloadable_attachment(user, file_id, locked=True)
        if not reveal_confirmation.may_reveal(request):
            return None
        number = (
            Source.objects.with_number().values_list("report_number", flat=True).get(pk=source_id)
        )
        access.note(request, AccessKind.REVEALED, target=source, patient_id=source.patient_id)
        return number


@dataclass(frozen=True)
class Evidence:
    pk: int
    sequence: int
    dispatch_id: int
    dispatch_number: str
    dispatch_revision_id: int
    test: str
    target_id: int | None
    recorded_at: datetime
    locations: tuple[Place, ...]
    attachment_id: int | None
    binding: str


def _verified():
    return Source.objects.filter(
        Func("pk", function="referrals_source_verified", output_field=BooleanField())
    )


@sensitive_variables()
def for_release(user, case_id, source_id, *, lock=False):
    """For a signing review or its recheck under the held actor and case, before the report.

    This verifies the source and its current patient association. Reporting checks target,
    earlier issues and the signer's review. No protected number, bytes or plain digest leave.
    """
    return _for_report(user, case_id, source_id, lock=lock, withdrawn=False)


@sensitive_variables()
def for_withdrawal(user, case_id, source_id, *, lock=False):
    """Evidence only for correcting a previously issued summary. Never a download grant.

    The reporting writer checks that exact issue and its amendment chain before signing.
    """
    return _for_report(user, case_id, source_id, lock=lock, withdrawn=True)


@sensitive_variables()
def _for_report(user, case_id, source_id, *, lock, withdrawn):
    from reports.services import can_add_addendum

    user = dispatch._reader(user)
    if not can_add_addendum(user) or not may_view(user):
        raise PermissionDenied
    if not valid_id(case_id) or not valid_id(source_id):
        return None
    if lock:
        if not at_read_committed():
            evidence.changed()
        lock_case_parts(actor=user, case_id=case_id, part_ids=[], open_only=False)
    try:
        case = dispatch._case(user, case_id)
        if not case.target_id:
            return None
        requests = Dispatch.objects.filter(case_id=case.pk, sources__pk=source_id).only("sequence")
        if lock:
            requests = requests.select_for_update(of=("self",))
        request = requests.get()
        state = _state(case, request, lock=lock, reporting=True)
    except Case.DoesNotExist, Dispatch.DoesNotExist, Attachment.DoesNotExist:
        return None
    source = state.latest
    if not source or source.pk != source_id:
        return None
    rule = "referrals_source_withdrawn" if withdrawn else "referrals_source_ready"
    verified = _verified().filter(
        Func("pk", function=rule, output_field=BooleanField()), pk=source_id
    )
    decision = verified.values_list("withdrawal__pk" if withdrawn else "pk", flat=True).first()
    if not decision:
        return None
    places = tuple(_locations([source])[source.pk])
    attachment = state.attachments[source_id]
    binding = evidence.digest(
        state.reading(case), source.pk, [p.pk for p in places], attachment.sha256
    )
    if withdrawn:
        binding = evidence.digest(WITHDRAW, decision, binding)
    return Evidence(
        source.pk,
        source.sequence,
        request.pk,
        dispatch.dispatch_number(case.number, request.sequence),
        state.revision_id,
        request.revisions.values_list("test", flat=True).get(pk=state.revision_id),
        source.target_id,
        source.recorded_at,
        places,
        None if withdrawn else attachment.pk,
        binding,
    )
