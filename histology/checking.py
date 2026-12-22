"""Staining and checking slides, rejecting a slide, and sending a case back to histology.

Histotechnologists and supervisors record that slides were stained and checked against their
block (who and when, each step once), and reject a slide with a reason, saying whether it is to be
cut again (histology.microtomy.cut_again makes the replacement). Pathologists, pathologists'
assistants and supervisors send a case that is ready for review back to histology with a reason;
histotechnologists and supervisors mark it ready again once its slides are complete
(histology.status). An administrator holds every one of these roles.

Each change holds the acting account, checks its role on that reading, locks what it decides from,
and records an attributed audit event in the same transaction, at READ COMMITTED. Lock order
(cases.services): the acting account; the case row FOR UPDATE and its parts in letter order
(cases.services.lock_case_parts); the slides named, by id, FOR UPDATE; then the case's open
send-back; a send-back then holds the case's gross photographs FOR SHARE (a photograph is
withdrawn holding only its own row, attachments.services). Every change of a case's slides, from
cutting to checking, takes the case row first, so whether a case is ready for review is read under
the case lock from what is committed.

The right record. Every change names the case and the slides within it; a slide of another case
is refused before anything is changed, and so is a step a slide has already had, or one it cannot
have (an unstained slide is not stained; a slide is checked once stained; a rejected slide has no
further step). Several slides are recorded together or not at all.

A closed case. A case at a closed stage (Signed out) takes no more work: the case lock
(cases.services.lock_case_parts) refuses it, with CLOSED, for every change here, a send-back and
a ready-again included.

Patient information. Nothing here reads or copies a patient's details. Reasons are narrative,
audited as written; their help says not to repeat a patient's name or identifiers.
"""

import json

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Sum
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from accounts.acting import hold_actors, scope
from accounts.roles import require_role
from attachments.models import Attachment
from cases import stages
from cases.models import Case
from cases.selectors import readable_cases
from cases.status import label_of
from consultations.return_guards import require_available
from core.audit import record_event, snapshot
from custody import events as custody
from cytology.coverage import screening_work
from further_work import links
from further_work.status import outstanding, work_count
from jobs.locks import share_lock
from referrals.guards import require_internal
from requisitions.status import require_material
from stain_runs.eligibility import checking_reasons, histories

from .microtomy import MAX_SLIDE_NUMBER, _hold, _lock_case, _pk, _read_committed, waiting
from .models import Block, Grossing, SendBack, Slide, SlideKind, slide_code
from .permissions import CUT_ROLES, SEND_BACK_ROLES
from .status import READY_FOR_REVIEW, slides_complete

MAX_SLIDES_AT_ONCE = 200
MAX_REASON = 1000

NOT_A_RECORD = "Choose a record from the list."
NOT_TEXT = "Give this as text."
NOT_A_FLAG = "Give yes or no."
NOT_A_NUMBER = "Give a whole number."
NOT_ALLOWED = "Your role does not permit this action."
NOTHING_CHOSEN = "Choose at least one slide."
TOO_MANY = f"Record at most {MAX_SLIDES_AT_ONCE} slides at a time."
SLIDE_TWICE = "Name each slide once."
SLIDE_NOT_IN_CASE = "A slide you chose is not in this case."
REASON_REQUIRED = "Give the reason."
REASON_TOO_LONG = f"Keep the reason to {MAX_REASON} characters."
UNSTAINED = "Slide {slide} is an unstained slide: it is not stained or checked."
REJECTED = "Slide {slide} was rejected: it has no further step."
ALREADY_STAINED = "Slide {slide} was recorded stained already, by {person} at {time}."
NOT_STAINED = "Slide {slide} is not recorded stained yet. Record it stained first."
ALREADY_CHECKED = "Slide {slide} was recorded checked already, by {person} at {time}."
ALREADY_REJECTED = "Slide {slide} was rejected already, by {person} at {time}."
NO_ROOM = (
    "Slide {slide} cannot be cut again: its block or part has no slide number left. Reject it "
    "without cutting it again."
)
STALE = (
    "Slide {slide} was changed by someone else meanwhile: it is now {state}. Nothing was saved; "
    "check the slide and try again."
)
CONTROLS_CHANGED = (
    "This form no longer matches the slide, its stain runs or its further work orders. "
    "Nothing was saved. Review the slide and its control results. "
    "Check how rejection affects any open orders."
)
NOT_READY = "This case is not ready for review, so it is not sent back. It is {status}."
HANDOFF_MOVED = (
    "This case's send-backs changed after this page was drawn: {state}. Nothing was saved: check "
    "the case, then send it back again if it still needs it."
)
WORK_MOVED = (
    "This case's grossing, gross photographs, blocks, slides, cytology or further work "
    "changed after this page was drawn. Nothing was saved. Check the case before you send it back."
)
ALREADY_SENT_BACK = "This case was sent back to histology already, by {person} at {time}."
NOT_SENT_BACK = "This case is not sent back to histology."
ALREADY_READY = "This case was marked ready again already, by {person} at {time}."
NOT_COMPLETE = (
    "The slides of this case are not complete. Review the remaining parts, blocks and slide "
    "work before marking it ready again."
)


def _text(name, value, *, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError({name: NOT_TEXT})
    value = value.strip()
    if required and not value:
        raise ValidationError({name: REASON_REQUIRED})
    if len(value) > MAX_REASON:
        raise ValidationError({name: REASON_TOO_LONG})
    return value


def _flag(name, value):
    if type(value) is not bool:
        raise ValidationError({name: NOT_A_FLAG})
    return value


def _number(name, value):
    if type(value) is not int or not 1 <= value <= 2**31 - 1:
        raise ValidationError({name: NOT_A_NUMBER})
    return value


def _slide_ids(slides):
    """The slide ids given (Slides or ids), read once: at least one, each once."""
    if isinstance(slides, (str, bytes)):
        raise ValidationError({"slides": NOT_A_RECORD})
    try:
        given = list(slides)
    except TypeError as exc:
        raise ValidationError({"slides": NOT_A_RECORD}) from exc
    ids = [_pk(item, Slide, "slides") for item in given]
    if not ids:
        raise ValidationError({"slides": NOTHING_CHOSEN})
    if len(ids) > MAX_SLIDES_AT_ONCE:
        raise ValidationError({"slides": TOO_MANY})
    if len(set(ids)) != len(ids):
        raise ValidationError({"slides": SLIDE_TWICE})
    return sorted(ids)


def _person(user):
    if user is None:
        return ""
    return " ".join(part for part in (user.first_name, user.last_name) if part) or user.username


def _when(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%d %H:%M")


def _lock_slides(current, case_id, slide_ids, *, against_blocks=False):
    """Lock the case and its parts, then the slides by id; each must be a slide of the case.
    Returns {slide id: (Slide, code)} read under the locks."""
    case, _parts = _lock_case(current, case_id, None)
    locked = list(
        Slide.objects.filter(pk__in=slide_ids, part__case_id=case.pk)
        .select_related("stained_by", "checked_by", "rejected_by")
        .order_by("pk")
        .select_for_update(of=("self",))
    )
    if len(locked) != len(slide_ids):
        raise ValidationError({"slides": SLIDE_NOT_IN_CASE})
    require_material(case.pk, {slide.part_id for slide in locked})
    blocks = {slide.block_id for slide in locked if slide.block_id} if against_blocks else ()
    require_internal(slides=slide_ids, blocks=blocks)
    require_available(slides=slide_ids, blocks=blocks)
    sources = dict(Slide.objects.filter(pk__in=slide_ids).values_list("pk", "part__designator"))
    numbers = dict(Slide.objects.filter(pk__in=slide_ids).values_list("pk", "block__number"))
    return case, {
        slide.pk: (slide, slide_code(sources[slide.pk], numbers[slide.pk], slide.number))
        for slide in locked
    }


def _audited(slide, code):
    state = snapshot(slide)
    state.update(
        slide=code,
        stained_at=slide.stained_at.isoformat() if slide.stained_at else None,
        stained_by=slide.stained_by_id,
        checked_at=slide.checked_at.isoformat() if slide.checked_at else None,
        checked_by=slide.checked_by_id,
        rejected_at=slide.rejected_at.isoformat() if slide.rejected_at else None,
        rejected_by=slide.rejected_by_id,
        rejected_reason=slide.rejected_reason,
        to_cut_again=slide.to_cut_again,
    )
    return state


def _refuse_rejected(slide, code):
    if slide.rejected_at is not None:
        raise ValidationError({"slides": REJECTED.format(slide=code)})


@transaction.atomic
def record_stained(*, actor, case_id, slides):
    """Record the slides named (of one case) stained now by the acting account. All or none."""
    case_id = _pk(case_id, Case, "case")
    slide_ids = _slide_ids(slides)
    current, readings = _hold(actor)
    with scope(readings):
        _case, locked = _lock_slides(current, case_id, slide_ids)
        for slide, code in locked.values():
            _refuse_rejected(slide, code)
            if slide.kind == SlideKind.RECEIVED and not slide.stain_revision_id:
                raise ValidationError({"slides": f"Slide {code} has no local stain request."})
            if slide.kind == SlideKind.UNSTAINED:
                raise ValidationError({"slides": UNSTAINED.format(slide=code)})
            if slide.stained_at is not None:
                raise ValidationError(
                    {
                        "slides": ALREADY_STAINED.format(
                            slide=code,
                            person=_person(slide.stained_by),
                            time=_when(slide.stained_at),
                        )
                    }
                )
        return _record_stained_locked(current, locked.values())


def _record_stained_locked(current, slides):
    """The once-only step shared with a completed run. Both callers hold the actor,
    case and active slides and have excluded slides previously recorded stained."""
    now = timezone.now()
    done = []
    for slide, code in slides:
        before = _audited(slide, code)
        slide.stained_at = now
        slide.stained_by = current
        slide.revision += 1
        slide.save(update_fields=["stained_at", "stained_by", "revision"])
        record_event(
            actor=current,
            action="slide.stained",
            obj=slide,
            before=before,
            after=_audited(slide, code),
        )
        done.append(slide)
    return done


@transaction.atomic
@stages.follow
def record_checked(*, actor, case_id, slides, by_scan=False):
    """Record the slides named (of one case) checked against their block now by the acting
    account. Each must be stained. All or none."""
    case_id = _pk(case_id, Case, "case")
    slide_ids = _slide_ids(slides)
    if type(by_scan) is not bool or (by_scan and len(slide_ids) != 1):
        raise ValidationError("Scan one slide at a time.")
    current, readings = _hold(actor)
    with scope(readings):
        _case, locked = _lock_slides(current, case_id, slide_ids, against_blocks=True)
        for slide, code in locked.values():
            _refuse_rejected(slide, code)
            if slide.kind == SlideKind.RECEIVED and not slide.stain_revision_id:
                raise ValidationError({"slides": f"Slide {code} has no local stain request."})
            if slide.kind == SlideKind.UNSTAINED:
                raise ValidationError({"slides": UNSTAINED.format(slide=code)})
            if slide.stained_at is None:
                raise ValidationError({"slides": NOT_STAINED.format(slide=code)})
            if slide.checked_at is not None:
                raise ValidationError(
                    {
                        "slides": ALREADY_CHECKED.format(
                            slide=code,
                            person=_person(slide.checked_by),
                            time=_when(slide.checked_at),
                        )
                    }
                )
        reasons = checking_reasons(current, slide_ids)
        for pk, (_, code) in locked.items():
            if reasons[pk]:
                raise ValidationError({"slides": f"Slide {code}. {reasons[pk]}"})
        seen = custody.position(case_id, "slide", slide_ids[0]) if by_scan else None
        now = seen.occurred_at if seen else timezone.now()
        done = []
        for slide, code in locked.values():
            before = _audited(slide, code)
            slide.checked_at = now
            slide.checked_by = current
            slide.revision += 1
            slide.save(update_fields=["checked_at", "checked_by", "revision"])
            record_event(
                actor=current,
                action="slide.checked",
                obj=slide,
                before=before,
                after=_audited(slide, code),
            )
            if seen:
                custody.checked(actor=current, case_id=case_id, slide=slide, seen=seen)
            done.append(slide)
        links.checked_locked(actor=current, slides=done)
        return done


def _state(slide):
    if slide.rejected_at is not None:
        return "rejected"
    if slide.checked_at is not None:
        return "checked"
    if slide.stained_at is not None:
        return "stained"
    return "received" if slide.kind == SlideKind.RECEIVED else "cut"


def rejection_orders(actor, case_id, slide_id):
    """An already scoped slide may be both an ordered output and the source of other work."""
    linked, _ = links.pinned_revision(slide_id)
    sources = outstanding().filter(
        case_id=case_id, case_id__in=readable_cases(actor), target=None, slide_id=slide_id
    )
    return linked, tuple(sources.order_by("pk").values_list("pk", flat=True))


def rejection_token(actor, case_id, slide, history, *, orders):
    """Each immutable run can count this slide once and add one immutable result.
    Include even open and abandoned runs shown on the form. A repeat need not
    change the slide's revision or the effective outcome. Include the recorded
    step as well, since a direct write need not advance the revision. A new
    request or cancellation can change the consequences of a rejection."""
    visits = [(visit.run_id, visit.outcome) for visit in history]
    facts = [actor.pk, case_id, slide.pk, slide.revision, _state(slide), visits, orders]
    return salted_hmac("histology.reject", json.dumps(facts), algorithm="sha256").hexdigest()


@transaction.atomic
@stages.follow
def reject_slide(
    *, actor, case_id, slide_id, expected_revision, reason, to_cut_again, seen_controls=None
):
    """Reject a slide with a reason, at any step before it is rejected, and say whether it is to be
    cut again: a slide to cut again holds the case in histology until it is (microtomy.cut_again).
    `expected_revision` is the slide's revision the form showed. Browser submissions
    must also carry the displayed control history. Direct callers have no form."""
    case_id = _pk(case_id, Case, "case")
    slide_id = _pk(slide_id, Slide, "slide")
    expected_revision = _number("expected_revision", expected_revision)
    reason = _text("reason", reason, required=True)
    to_cut_again = _flag("to_cut_again", to_cut_again)
    current, readings = _hold(actor)
    with scope(readings):
        _case, locked = _lock_slides(current, case_id, [slide_id])
        slide, code = locked[slide_id]
        if slide.rejected_at is not None:
            raise ValidationError(
                ALREADY_REJECTED.format(
                    slide=code, person=_person(slide.rejected_by), time=_when(slide.rejected_at)
                )
            )
        if slide.revision != expected_revision:
            raise ValidationError(STALE.format(slide=code, state=_state(slide)))
        if seen_controls is not None:
            history = histories(current, [slide.pk]).get(slide.pk, ())
            orders = rejection_orders(current, case_id, slide.pk)
            token = rejection_token(current, case_id, slide, history, orders=orders)
            if not isinstance(seen_controls, str) or not constant_time_compare(
                token, seen_controls
            ):
                raise ValidationError(CONTROLS_CHANGED)
        if to_cut_again and slide.kind == SlideKind.RECEIVED and not slide.block_id:
            raise ValidationError({"to_cut_again": "This received slide has no source block."})
        if to_cut_again and not _room_to_cut_again(slide):
            raise ValidationError({"to_cut_again": NO_ROOM.format(slide=code)})
        before = _audited(slide, code)
        slide.rejected_at = timezone.now()
        slide.rejected_by = current
        slide.rejected_reason = reason
        slide.to_cut_again = to_cut_again
        slide.revision += 1
        slide.save(
            update_fields=[
                "rejected_at",
                "rejected_by",
                "rejected_reason",
                "to_cut_again",
                "revision",
            ]
        )
        record_event(
            actor=current,
            action="slide.rejected",
            obj=slide,
            before=before,
            after=_audited(slide, code),
            reason=reason,
        )
        links.rejected_locked(actor=current, slide=slide)
        return slide


def _room_to_cut_again(slide):
    """Whether the slide's block (or part, for a preparation) has a number left for one more
    slide cut again, after the numbers kept for those already waiting (read under the case lock,
    which every cut and rejection takes)."""
    highest = (
        Slide.objects.filter(part_id=slide.part_id, block_id=slide.block_id)
        .order_by("-number")
        .values_list("number", flat=True)
        .first()
    )
    return highest + waiting(slide.part_id, slide.block_id) < MAX_SLIDE_NUMBER


def _audited_send_back(send_back):
    state = snapshot(send_back)
    state.update(
        case=send_back.case_id,
        sent_at=send_back.sent_at.isoformat(),
        sent_by=send_back.sent_by_id,
        resolved_at=send_back.resolved_at.isoformat() if send_back.resolved_at else None,
        resolved_by=send_back.resolved_by_id,
    )
    return state


def _hold_with_role(actor, roles):
    current, readings = _hold_any(actor)
    require_role(current, *roles)
    return current, readings


def _hold_any(actor):
    """The acting account held (accounts.acting); its role is checked by the caller."""
    _read_committed()
    readings = hold_actors([actor]) if getattr(actor, "pk", None) else []
    current = readings[0] if readings else None
    if current is None:
        raise PermissionDenied(NOT_ALLOWED)
    return current, readings


def _count(name, value, high=2**31 - 1):
    if type(value) is not int or not 0 <= value <= high:
        raise ValidationError({name: NOT_A_NUMBER})
    return value


def handoffs(case_id):
    """How many send-back steps the case has had: each time it was sent back, and each time it was
    marked ready again. A send-back form carries the number it was drawn with (`seen_handoffs`):
    any send-back or ready again since then changes it."""
    found = SendBack.objects.filter(case_id=case_id).aggregate(
        sent=Count("pk"), resolved=Count("resolved_at")
    )
    return found["sent"] + found["resolved"]


GROSS_PHOTOGRAPHS = "histology.grossing"


def histology_work(case_id, *, lock=False):
    """A number that grows with every change of the case's histology: each part grossed or its
    grossing corrected, each gross photograph added or withdrawn, each block added or withdrawn,
    each cassette counted in a run, each embedding, each slide cut, its steps and its stain run
    memberships and results, each cytology part record and screening revision, and each
    further-work order and event. A send-back form carries
    this number. Every such change takes the case row first except a photograph's withdrawal.
    With `lock` (under the case lock) the photographs are held FOR SHARE before they are counted,
    so the number is what is committed."""
    from processing.models import Embedding, Member
    from stain_runs.models import Member as StainMember

    # Only actual work changes this evidence. A planned row, a repeat scan and
    # sealing a run with missing cassettes make no new fact about a block.
    total = work_count(case_id) + screening_work(case_id)
    total += Member.objects.filter(expected__case_id=case_id).count()
    total += Embedding.objects.filter(case_id=case_id).count()
    visits = StainMember.objects.filter(expected__case_id=case_id).aggregate(
        counted=Count("pk"), closed=Count("expected__run__result")
    )
    total += visits["counted"] + visits["closed"]
    for model in (Grossing, Block, Slide):
        found = model.objects.filter(part__case_id=case_id).aggregate(
            rows=Count("pk"), revisions=Sum("revision")
        )
        total += found["rows"] + (found["revisions"] or 0)
    grossed = Grossing.objects.filter(part__case_id=case_id).values_list("pk", flat=True)
    grossings = [str(pk) for pk in grossed]
    photographs = Attachment.objects.filter(owner_type=GROSS_PHOTOGRAPHS, owner_id__in=grossings)
    if lock:
        share_lock(Attachment, list(photographs.values_list("pk", flat=True)))
    found = photographs.aggregate(rows=Count("pk"), withdrawn=Count("withdrawn_at"))
    return total + found["rows"] + found["withdrawn"]


def handoff_state(case_id):
    """The case's latest send-back in words, as it is now (for a message)."""
    latest = (
        SendBack.objects.filter(case_id=case_id)
        .select_related("sent_by", "resolved_by")
        .order_by("-pk")
        .first()
    )
    if latest is None:
        return "it has never been sent back to histology"
    sent = f"it was sent back to histology by {_person(latest.sent_by)} at {_when(latest.sent_at)}"
    if latest.resolved_at is None:
        return f"{sent} and is still there"
    return (
        f"{sent} and marked ready again by {_person(latest.resolved_by)} at "
        f"{_when(latest.resolved_at)}"
    )


@transaction.atomic
@stages.follow
def send_back(*, actor, case_id, reason, seen_handoffs, seen_work=None):
    """Send a case that is ready for review back to histology, with a reason. It stays in
    histology, whatever its slides, until histology marks it ready again. `seen_handoffs` is the
    case's handoffs() when the form was drawn: a send-back or a ready again since then is a change
    the person did not see, and the change is refused. `seen_work` is the case's histology_work()
    when the form was drawn (a form always sends it; a direct caller may leave it out): a change of
    the case's work since then is refused too, even when the case is ready
    for review again, so a page the person last saw in histology never sends it back."""
    case_id = _pk(case_id, Case, "case")
    reason = _text("reason", reason, required=True)
    seen_handoffs = _count("seen_handoffs", seen_handoffs)
    seen_work = None if seen_work is None else _count("seen_work", seen_work, high=2**63 - 1)
    current, readings = _hold_with_role(actor, SEND_BACK_ROLES)
    with scope(readings):
        case, _parts = _lock_case(current, case_id, None)
        open_now = (
            SendBack.objects.filter(case_id=case.pk, resolved_at__isnull=True)
            .select_related("sent_by")
            .select_for_update(of=("self",))
            .first()
        )
        if open_now is not None:
            raise ValidationError(
                ALREADY_SENT_BACK.format(
                    person=_person(open_now.sent_by), time=_when(open_now.sent_at)
                )
            )
        if handoffs(case.pk) != seen_handoffs:
            raise ValidationError(HANDOFF_MOVED.format(state=handoff_state(case.pk)))
        if seen_work is not None and histology_work(case.pk, lock=True) != seen_work:
            raise ValidationError(WORK_MOVED)
        if case.status != READY_FOR_REVIEW:
            raise ValidationError(NOT_READY.format(status=label_of(case.status).lower()))
        made = SendBack.objects.create(
            case_id=case.pk, sent_at=timezone.now(), sent_by=current, reason=reason
        )
        record_event(
            actor=current,
            action="case.sent_back",
            obj=made,
            after=_audited_send_back(made),
            reason=reason,
        )
        return made


@transaction.atomic
@stages.follow
def mark_ready_again(*, actor, case_id, send_back_id):
    """Resolve a send-back once material is complete. Screening can still be pending.
    `send_back_id` is the send-back the page showed: one marked ready meanwhile is refused."""
    case_id = _pk(case_id, Case, "case")
    send_back_id = _pk(send_back_id, SendBack, "send_back")
    current, readings = _hold_with_role(actor, CUT_ROLES)
    with scope(readings):
        case, _parts = _lock_case(current, case_id, None)
        found = (
            SendBack.objects.filter(pk=send_back_id, case_id=case.pk)
            .select_related("resolved_by")
            .select_for_update(of=("self",))
            .first()
        )
        if found is None:
            raise ValidationError(NOT_SENT_BACK)
        if found.resolved_at is not None:
            raise ValidationError(
                ALREADY_READY.format(
                    person=_person(found.resolved_by), time=_when(found.resolved_at)
                )
            )
        # Read in a fresh statement after the case lock: every change of the case's slides takes
        # that lock first, so this sees what is committed.
        if not Case.objects.filter(pk=case.pk).filter(slides_complete()).exists():
            raise ValidationError(NOT_COMPLETE)
        before = _audited_send_back(found)
        found.resolved_at = timezone.now()
        found.resolved_by = current
        found.revision += 1
        found.save(update_fields=["resolved_at", "resolved_by", "revision"])
        record_event(
            actor=current,
            action="case.ready_again",
            obj=found,
            before=before,
            after=_audited_send_back(found),
        )
        return found
