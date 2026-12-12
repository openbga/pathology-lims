"""Place or advance one request, including an audit for every committed step.

Lock the account and submission, catalog before case, parts by sequence, block,
slides and order before any assignment or report. All changes serialize on the
case. The signed-case path only appends its own events, never an original slide.
"""

from contextlib import contextmanager

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Max
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from cases.selectors import readable_cases
from cases.services import lock_case_parts
from catalog.models import CaseKind, CaseType, Stain, StainKind, StainRevision
from catalog.selectors import current_revision, stain_as_frozen
from core.concurrency import at_read_committed
from custody.material import valid_id
from histology.models import Block, Slide, SlideKind
from histology.permissions import can_check
from histology.status import READY_FOR_REVIEW
from jobs.locks import share_lock
from reports.models import Report
from reports.stage import SIGNED_OUT
from requisitions.status import require_material
from signout.models import Assignment
from signout.permissions import can_take
from stain_runs import evidence as controls
from stain_runs.eligibility import RUN_KINDS

from . import evidence, history, selectors
from .models import REASON_MAX, Event, EventKind, Kind, Observation, Order
from .permissions import responsible
from .status import FURTHER_WORK

SUBMISSION_LOCK = 19619


def _changed():
    raise ValidationError(evidence.CHANGED, code="changed")


def _reason(value):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValidationError({"reason": "Give the reason."})
    if len(value.strip()) > REASON_MAX:
        raise ValidationError({"reason": f"Keep the reason to {REASON_MAX} characters."})
    return value.strip()


@contextmanager
def _change(actor, action, case_id, order_id, token):
    """Serialize double submissions before taking any case or material locks."""
    try:
        with transaction.atomic():
            if not at_read_committed():
                raise ValidationError("Further work requires READ COMMITTED isolation.")
            current = hold_actor(actor) if valid_id(getattr(actor, "pk", None)) else None
            ordering = action in ("place", "cancel", "invalidate")
            if current is None or not (can_take(current) if ordering else can_check(current)):
                raise PermissionDenied
            claim = evidence.read(current, action, case_id, order_id, token)
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_advisory_xact_lock(%s, %s)",
                    [SUBMISSION_LOCK, claim.pk.int % (2**31)],
                )
            yield current, claim
    except IntegrityError as exc:
        diag = getattr(exc.__cause__, "diag", None)
        if getattr(diag, "constraint_name", None) != "further_work_time":
            raise
        raise ValidationError(
            "The server clock is behind the recorded work. Try again later.", code="time_order"
        ) from None


def _hold_revision(revision_id):
    if revision_id is None:
        return None
    stain_id = (
        StainRevision.objects.filter(pk=revision_id).values_list("stain_id", flat=True).first()
    )
    if (
        not share_lock(Stain, [stain_id])
        or not Stain.objects.filter(pk=stain_id, is_active=True).exists()
    ):
        _changed()
    revision = current_revision(stain_id)
    if revision is None or revision.pk != revision_id:
        _changed()
    return revision


def _kind(kind, source, revision):
    if kind not in Kind.values:
        raise ValidationError({"kind": "Choose the kind of work."})
    if source.block_id is None and kind not in RUN_KINDS:
        raise ValidationError({"source": "Choose a block or a slide cut from a block."})
    if kind == Kind.UNSTAINED:
        if revision is not None:
            raise ValidationError({"revision_id": "An unstained slide takes no stain."})
        return
    expected = kind if kind in RUN_KINDS else StainKind.ROUTINE
    if revision is None or stain_as_frozen(revision).kind != expected:
        raise ValidationError({"revision_id": "Choose a stain for this kind of work."})


def _authority(current, case_id, signed):
    if signed:
        Report.objects.select_for_update().only("pk").get(case_id=case_id)
    else:
        list(
            Assignment.objects.filter(case_id=case_id)
            .select_for_update()
            .order_by("sequence")
            .values_list("pk", flat=True)
        )
    case = selectors._review_case(current, case_id)
    if case is None or (case.status == SIGNED_OUT) != signed:
        _changed()
    return case


def _require_owner(current, case):
    if not responsible(current, signed=case.status == SIGNED_OUT, assignee=case.assignee):
        raise PermissionDenied


@sensitive_variables()
def place(
    *,
    actor,
    case_id,
    token,
    source,
    kind,
    reason,
    revision_id=None,
    target_id=None,
    replaces_id=None,
):
    """Create a request against the material and revision the pathologist reviewed."""
    with _change(actor, "place", case_id, None, token) as (current, claim):
        if any(
            key is not None and not valid_id(key) for key in (revision_id, target_id, replaces_id)
        ):
            _changed()
        reason = _reason(reason)
        signed = target_id is not None
        scope = readable_cases(current).filter(pk=case_id)
        case_type = scope.values_list("case_type_id", flat=True).first()
        if not share_lock(CaseType, [case_type]):
            _changed()
        saved = Order.objects.filter(
            submission_id=claim.pk, ordered_by=current, case_id=case_id
        ).first()
        revision = _hold_revision(revision_id) if not saved else None
        locked, _ = lock_case_parts(actor=current, case_id=case_id, open_only=not signed)
        if (locked.status == SIGNED_OUT) != signed:
            _changed()
        selected = next(
            (
                row
                for row, _ in selectors._sources(
                    scope.values_list("pk", "number", named=True).get()
                )
                if row.key == source
            ),
            None,
        )
        if selected is None:
            _changed()
        require_material(case_id, [selected.part_id])
        share_lock(Block, [selected.block_id])
        share_lock(Slide, [selected.slide_id])
        if replaces_id:
            Order.objects.filter(case_id=case_id, pk=replaces_id).select_for_update().first()
        case = _authority(current, case_id, signed)
        _require_owner(current, case)
        values = dict(
            case_id=case_id,
            part_id=selected.part_id,
            block_id=None if selected.slide_id else selected.block_id,
            slide_id=selected.slide_id,
            kind=kind,
            reason=reason,
            target_id=target_id,
            replaces_id=replaces_id,
            stain_revision_id=revision_id,
        )
        if saved:
            if any(getattr(saved, key) != value for key, value in values.items()):
                _changed()
            return saved
        if case.case_type__kind != CaseKind.SURGICAL or case.status not in (
            READY_FOR_REVIEW,
            FURTHER_WORK,
            SIGNED_OUT,
        ):
            _changed()
        choices, reading = selectors._order_choices(current, case)
        if (
            claim.reading != reading
            or selected not in choices.sources
            or (signed and target_id not in {row.pk for row in choices.targets})
            or (replaces_id and replaces_id not in {row.pk for row in choices.replacements})
            or (revision_id and revision_id not in {row.pk for row in choices.revisions})
        ):
            _changed()
        _kind(kind, selected, revision)
        latest = Order.objects.filter(case_id=case_id).aggregate(number=Max("sequence"))["number"]
        order = Order.objects.create(
            **values,
            ordered_by=current,
            sequence=(latest or 0) + 1,
            submission_id=claim.pk,
            assignment_id=None if signed else case.assignment_id,
            patient_id=case.patient_id,
            checksum=revision.data_sha256 if revision else "",
        )
        history.record_order(current, order)
        return order


def _locked(current, case_id, order_id, action):
    # The source relationships and the request mode are immutable. Only the
    # order's identity is used before taking its case lock.
    source = (
        Order.objects.filter(pk=order_id, case_id=case_id, case_id__in=readable_cases(current))
        .values_list("part_id", "block_id", "slide_id", "slide__block_id", "target_id", named=True)
        .first()
    )
    if source is None:
        _changed()
    signed = source.target_id is not None
    locked, parts = lock_case_parts(
        actor=current, case_id=case_id, part_ids=[source.part_id], open_only=not signed
    )
    if (locked.status == SIGNED_OUT) != signed:
        _changed()
    require_material(case_id, [source.part_id])
    share_lock(Block, [source.block_id or source.slide__block_id])
    slides = Event.objects.filter(order_id=order_id, kind=EventKind.OUTPUT).values_list(
        "slide_id", flat=True
    )
    share_lock(Slide, [source.slide_id, *slides])
    Order.objects.select_for_update().only("pk").get(pk=order_id, case_id=case_id)
    if action in ("scan", "end", "abandon"):
        Event.objects.filter(
            order_id=order_id, kind=EventKind.STARTED
        ).select_for_update().order_by("-sequence").first()
    case = _authority(current, case_id, signed)
    if action in ("cancel", "invalidate"):
        _require_owner(current, case)
    elif not can_check(current):
        raise PermissionDenied
    review = next(selectors._readings(current, case, order_id))
    return case, parts[0], review


def _produce(current, case, part, review, submission):
    order = review.order
    output = review.progress.output
    if order.target_id:
        fields = {"output_number": output.output_number + 1 if output else 1}
    else:
        from histology.microtomy import cut_ordered_locked

        block = order.block if order.block_id else order.slide.block
        kind = order.kind
        if kind in RUN_KINDS:
            kind = SlideKind.INITIAL if block else order.slide.kind
        slide = cut_ordered_locked(
            actor=current,
            part=part,
            block=block,
            kind=SlideKind(kind),
            revision=order.stain_revision,
            first=review.first,
        )
        fields = {"slide": slide}
    return history.output(
        current, order, patient_id=case.patient_id, submission_id=submission.pk, **fields
    )


@sensitive_variables()
def _scan_fields(current, submission, review, identifier, saved):
    if (
        not isinstance(identifier, str)
        or not identifier.strip()
        or len(identifier) > 128
        or "\0" in identifier
    ):
        raise ValidationError({"identifier": "Enter or scan the full output identifier."})
    if saved:
        number = f"{review.detail.number}-{saved.output_number}"
        run_id = saved.run_id
        already = saved.observation == Observation.ALREADY
    else:
        number = review.detail.output
        run_id = review.detail.run.pk
        already = review.detail.run.matched
    if identifier != number:
        return dict(observation=Observation.MISMATCH)
    return dict(
        observation=Observation.ALREADY if already else Observation.MATCHED,
        match_digest=evidence.match_digest(current, submission, run_id, review.order, identifier),
    )


@sensitive_variables()
def _run_fields(current, submission, review, action, saved, fields):
    if action == "start":
        stainer, _ = controls.selection(fields["stainer"], [review.order.pk])
        controls.declaration(review.detail.stain, fields["fluorescent"])
        return dict(stainer=stainer, fluorescent=fields["fluorescent"])
    run = saved.run if saved else review.detail.run
    if action == "scan":
        data = _scan_fields(current, submission, review, fields["identifier"], saved)
    elif action == "end":
        data = controls.completion(review.detail.stain, run.fluorescent, **fields)
    else:
        data = controls.abandonment(fields["reason"])
    return dict(run_id=run.pk, **data)


@sensitive_variables()
def _act(actor, case_id, order_id, token, action, kind, **fields):
    with _change(actor, action, case_id, order_id, token) as (current, submission):
        case, part, review = _locked(current, case_id, order_id, action)
        saved = Event.objects.filter(
            submission_id=submission.pk, order_id=order_id, actor=current, kind=kind
        ).first()
        if not saved and (
            submission.reading != review.digest or action not in review.detail.tokens
        ):
            _changed()
        if action == "produce":
            return saved or _produce(current, case, part, review, submission)
        if action in ("cancel", "invalidate"):
            fields = {"reason": _reason(fields["reason"])}
        elif action in ("start", "scan", "end", "abandon"):
            fields = _run_fields(current, submission, review, action, saved, fields)
        if saved:
            if any(getattr(saved, key) != value for key, value in fields.items()):
                _changed()
            return saved
        output = review.progress.output
        number = None if action == "cancel" else output.output_number
        event = history.append(
            current,
            review.order,
            kind,
            output_number=number,
            submission_id=submission.pk,
            patient_id=case.patient_id,
            **fields,
        )
        if kind == EventKind.ENDED and not review.progress.stained:
            history.append(
                current,
                review.order,
                EventKind.STAINED,
                patient_id=case.patient_id,
                output_number=number,
            )
        return event


def produce(*, actor, case_id, order_id, token):
    return _act(actor, case_id, order_id, token, "produce", EventKind.OUTPUT)


def cancel(*, actor, case_id, order_id, token, reason):
    return _act(actor, case_id, order_id, token, "cancel", EventKind.CANCELLED, reason=reason)


def invalidate(*, actor, case_id, order_id, token, reason):
    return _act(actor, case_id, order_id, token, "invalidate", EventKind.INVALIDATED, reason=reason)


def stain(*, actor, case_id, order_id, token):
    return _act(actor, case_id, order_id, token, "stain", EventKind.STAINED)


def check(*, actor, case_id, order_id, token):
    return _act(actor, case_id, order_id, token, "check", EventKind.COMPLETED)


def start(*, actor, case_id, order_id, token, stainer, fluorescent=None):
    return _act(
        actor,
        case_id,
        order_id,
        token,
        "start",
        EventKind.STARTED,
        stainer=stainer,
        fluorescent=fluorescent,
    )


@sensitive_variables()
def scan(*, actor, case_id, order_id, token, identifier):
    return _act(actor, case_id, order_id, token, "scan", EventKind.SCANNED, identifier=identifier)


@sensitive_variables()
def end(
    *, actor, case_id, order_id, token, control_reference="", reaction="", positive="", negative=""
):
    return _act(
        actor,
        case_id,
        order_id,
        token,
        "end",
        EventKind.ENDED,
        control_reference=control_reference,
        reaction=reaction,
        positive=positive,
        negative=negative,
    )


def abandon(*, actor, case_id, order_id, token, reason):
    return _act(actor, case_id, order_id, token, "abandon", EventKind.ABANDONED, reason=reason)
