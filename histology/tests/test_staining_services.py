"""Staining, checking, rejecting, cutting again and sending a case back (histology.checking,
histology.microtomy.cut_again): roles, the audit event of each change, all-or-none, typed
boundaries, the case's status and the queues built on them. Synthetic data only."""

import json
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Max

from cases.status import status_of
from catalog.models import Stain
from catalog.selectors import current_revision
from catalog.services import update_stain
from core.models import AuditEvent
from histology.checking import (
    mark_ready_again,
    record_checked,
    record_stained,
    reject_slide,
    send_back,
)
from histology.microtomy import Cut, cut_again, cut_slides, prepare_from_part, replacement_kind
from histology.models import Block, SendBack, Slide
from histology.selectors import (
    case_send_backs,
    case_slides,
    microtomy_queue,
    slide_by_identifier,
    staining_queue,
)
from histology.services import gross_part, withdraw_block
from histology.tests.helpers import accession_case

pytestmark = pytest.mark.django_db

CUTTERS = ["histotechnologist", "supervisor", "admin"]
NOT_CUTTERS = ["pathologist", "pathologists_assistant", "client_services", "billing", "portal"]
SEND_BACKERS = ["pathologist", "pathologists_assistant", "supervisor", "admin"]
NOT_SEND_BACKERS = ["histotechnologist", "billing", "client_services", "portal"]
STEPS = ["stained", "checked", "rejected", "cut_again", "ready_again"]


def seen(case_id):
    """How many times the case was sent back: the claim a send-back form carries."""
    from histology.models import SendBack

    return SendBack.objects.filter(case_id=case_id).count()


@pytest.fixture
def actors(make_user, clinic):
    return {
        "histotechnologist": make_user("histo-x", "histotechnologist"),
        "supervisor": make_user("super-x", "supervisor"),
        "admin": make_user("admin-x", "admin"),
        "pathologist": make_user("path-x", "pathologist"),
        "pathologists_assistant": make_user("pa-x", "pathologists_assistant"),
        "client_services": make_user("cs-x", "client_services"),
        "billing": make_user("bill-x", "billing"),
        "portal": make_user("portal-x", client=clinic),
    }


@pytest.fixture
def blocks(grossed, parts):
    return list(Block.objects.filter(part=parts[0]).order_by("number"))


@pytest.fixture
def b_blocks(assistant, case, parts, grossed):
    """Part B grossed with one block (B1): every part of the case is grossed."""
    return gross(assistant, case, parts[1], ["Single"])


@pytest.fixture
def histo(actors):
    return actors["histotechnologist"]


def gross(assistant, case, part, notes, submission="entire"):
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=part.pk,
        description="Received in formalin.",
        submission=submission,
        tissue_kept=False,
        blocks=notes,
    )
    return list(Block.objects.filter(part=part).order_by("number"))


def he_id():
    return Stain.objects.get(code="HE").pk


def cut(actor, case, block, count=1, kind="initial"):
    """`count` slides cut from `block`, numbered next."""
    first = (Slide.objects.filter(block=block).aggregate(top=Max("number"))["top"] or 0) + 1
    return cut_slides(
        actor=actor,
        case_id=case.pk,
        cuts=[Cut(block.pk, first, count)],
        kind=kind,
        stain=None if kind == "unstained" else he_id(),
    )


def stain(actor, case, *slides):
    return record_stained(actor=actor, case_id=case.pk, slides=[s.pk for s in slides])


def check(actor, case, *slides):
    return record_checked(actor=actor, case_id=case.pk, slides=[s.pk for s in slides])


def reject(actor, case, slide, *, to_cut_again=True, reason="Folded section."):
    slide.refresh_from_db()
    return reject_slide(
        actor=actor,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason=reason,
        to_cut_again=to_cut_again,
    )


def recut(actor, case, slide, **changes):
    first = Slide.objects.filter(block_id=slide.block_id).aggregate(top=Max("number"))["top"]
    args = {"first": (first or 0) + 1, "stain": he_id()} | changes
    return cut_again(actor=actor, case_id=case.pk, slide_id=slide.pk, **args)


def done(actor, case, *slides):
    """Stain and check the slides."""
    stain(actor, case, *slides)
    check(actor, case, *slides)


def status(user, case):
    return status_of(user, case)


def state():
    """Every slide, send-back and audit event as stored, to show a refusal changed nothing."""
    return (
        list(Slide.objects.order_by("pk").values()),
        list(SendBack.objects.order_by("pk").values()),
        AuditEvent.objects.count(),
    )


def assert_no_patient(patient, action):
    events = AuditEvent.objects.filter(action=action)
    assert events
    for event in events:
        text = json.dumps([event.before, event.after, event.reason])
        for value in ("Zzcasefamily", "Qqcasegiven", patient.number):
            assert value not in text


@pytest.fixture
def ready(case, blocks, b_blocks, he, histo):
    """A case ready for review: three slides (A1-1, A2-1, B1-1) stained and checked."""
    slides = [cut(histo, case, block)[0] for block in (*blocks, *b_blocks)]
    done(histo, case, *slides)
    assert status(histo, case) == "ready_for_review"
    return slides


@pytest.fixture
def world(case, blocks, b_blocks, he, actors):
    return SimpleNamespace(case=case, blocks=blocks, b_blocks=b_blocks, actors=actors)


def make_step(step, w):
    """Bring the case to where `step` can be taken: (run(actor), the audit action it writes)."""
    maker, pathologist = w.actors["histotechnologist"], w.actors["pathologist"]
    case = w.case
    if step == "ready_again":
        slides = [cut(maker, case, block)[0] for block in (*w.blocks, *w.b_blocks)]
        done(maker, case, *slides)
        found = send_back(
            actor=pathologist,
            case_id=case.pk,
            reason="A slide is missing.",
            seen_send_backs=seen(case.pk),
        )
        return (
            lambda actor: mark_ready_again(actor=actor, case_id=case.pk, send_back_id=found.pk),
            "case.ready_again",
        )
    slide = cut(maker, case, w.blocks[0])[0]
    if step == "stained":
        return lambda actor: stain(actor, case, slide), "slide.stained"
    if step == "checked":
        stain(maker, case, slide)
        return lambda actor: check(actor, case, slide), "slide.checked"
    if step == "rejected":
        return lambda actor: reject(actor, case, slide), "slide.rejected"
    reject(maker, case, slide)
    return lambda actor: recut(actor, case, slide), "slide.cut_again"


# --- Roles --------------------------------------------------------------------------------------


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("role", CUTTERS)
def test_cutting_roles_take_each_step_and_it_is_audited_once(world, patient, step, role):
    run, action = make_step(step, world)
    before = AuditEvent.objects.filter(action=action).count()
    actor = world.actors[role]
    run(actor)
    events = AuditEvent.objects.filter(action=action).order_by("occurred_at")
    assert events.count() == before + 1
    assert events.last().actor_id == actor.pk
    assert_no_patient(patient, action)


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("role", NOT_CUTTERS)
def test_other_roles_are_refused_each_step_and_nothing_is_saved(world, step, role):
    run, _action = make_step(step, world)
    before = state()
    with pytest.raises(PermissionDenied):
        run(world.actors[role])
    assert state() == before


@pytest.mark.parametrize("role", SEND_BACKERS)
def test_reviewing_roles_send_a_ready_case_back(ready, case, actors, patient, role):
    found = send_back(
        actor=actors[role],
        case_id=case.pk,
        reason="A slide is broken.",
        seen_send_backs=seen(case.pk),
    )
    assert found.sent_by_id == actors[role].pk and found.resolved_at is None
    event = AuditEvent.objects.get(action="case.sent_back")
    assert event.actor_id == actors[role].pk and event.object_id == str(found.pk)
    assert event.object_type == "histology.sendback"
    assert_no_patient(patient, "case.sent_back")


@pytest.mark.parametrize("role", NOT_SEND_BACKERS)
def test_other_roles_do_not_send_a_case_back(ready, case, actors, role):
    before = state()
    with pytest.raises(PermissionDenied):
        send_back(
            actor=actors[role],
            case_id=case.pk,
            reason="A slide is broken.",
            seen_send_backs=seen(case.pk),
        )
    assert state() == before


def test_an_anonymous_actor_is_refused(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0])[0]
    with pytest.raises(PermissionDenied):
        record_stained(actor=None, case_id=case.pk, slides=[slide.pk])


# --- Staining and checking ----------------------------------------------------------------------


def test_stained_records_who_and_when_and_one_event_per_slide(case, blocks, he, histo, patient):
    slides = cut(histo, case, blocks[0], count=3)
    made = stain(histo, case, *slides)
    assert len(made) == 3
    for slide in Slide.objects.all():
        assert slide.stained_by_id == histo.pk and slide.stained_at is not None
        assert slide.revision == 2 and slide.checked_at is None
    events = AuditEvent.objects.filter(action="slide.stained")
    assert sorted(e.object_id for e in events) == sorted(str(s.pk) for s in slides)
    assert sorted(e.after["slide"] for e in events) == ["A1-1", "A1-2", "A1-3"]
    assert all(e.before["stained_at"] is None and e.after["stained_at"] for e in events)
    assert_no_patient(patient, "slide.stained")


def test_checked_records_who_and_when_and_one_event_per_slide(
    case, blocks, he, histo, supervisor, patient
):
    slides = cut(histo, case, blocks[0], count=2)
    stain(histo, case, *slides)
    check(supervisor, case, *slides)
    for slide in Slide.objects.all():
        assert slide.checked_by_id == supervisor.pk and slide.stained_by_id == histo.pk
        assert slide.checked_at >= slide.stained_at
    events = AuditEvent.objects.filter(action="slide.checked")
    assert sorted(e.after["slide"] for e in events) == ["A1-1", "A1-2"]
    assert events.count() == 2
    assert_no_patient(patient, "slide.checked")


def test_a_batch_with_one_ineligible_slide_changes_none_and_writes_no_event(
    case, blocks, he, histo
):
    first, second = cut(histo, case, blocks[0], count=2)
    stain(histo, case, first)
    before = state()
    with pytest.raises(ValidationError, match="A1-1"):
        stain(histo, case, second, first)
    assert state() == before
    assert Slide.objects.get(pk=second.pk).stained_at is None
    assert AuditEvent.objects.filter(action="slide.stained").count() == 1


def test_a_check_batch_with_a_slide_not_stained_changes_none(case, blocks, he, histo):
    first, second = cut(histo, case, blocks[0], count=2)
    stain(histo, case, first)
    before = state()
    with pytest.raises(ValidationError, match="A1-2 is not recorded stained"):
        check(histo, case, first, second)
    assert state() == before


def test_a_slide_of_another_case_is_refused_and_nothing_changes(
    case, blocks, he, histo, accessioner, accession_args, assistant
):
    other = accession_case(actor=accessioner, **accession_args())
    foreign_block = gross(assistant, other, other.parts.get(), ["Foreign"])[0]
    foreign = cut(histo, other, foreign_block)[0]
    mine = cut(histo, case, blocks[0])[0]
    before = state()
    for call in (stain, check):
        with pytest.raises(ValidationError, match="not in this case"):
            call(histo, case, mine, foreign)
        with pytest.raises(ValidationError, match="not in this case"):
            call(histo, case, foreign)
    with pytest.raises(ValidationError, match="not in this case"):
        reject(histo, case, foreign)
    assert state() == before


def test_a_slide_that_does_not_exist_is_refused(case, blocks, he, histo):
    with pytest.raises(ValidationError, match="not in this case"):
        record_stained(actor=histo, case_id=case.pk, slides=[10**9])


def test_a_case_that_does_not_exist_is_refused(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0])[0]
    with pytest.raises(ValidationError):
        record_stained(actor=histo, case_id=10**9, slides=[slide.pk])


def test_an_unstained_slide_is_neither_stained_nor_checked(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0], kind="unstained")[0]
    with pytest.raises(ValidationError, match="A1-1 is an unstained slide"):
        stain(histo, case, slide)
    with pytest.raises(ValidationError, match="A1-1 is an unstained slide"):
        check(histo, case, slide)
    slide.refresh_from_db()
    assert slide.stained_at is None and slide.checked_at is None
    assert not AuditEvent.objects.filter(action__in=["slide.stained", "slide.checked"]).exists()


def test_a_slide_not_stained_yet_is_not_checked(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0])[0]
    with pytest.raises(ValidationError, match="A1-1 is not recorded stained yet"):
        check(histo, case, slide)
    assert Slide.objects.get().checked_at is None


def test_a_slide_stained_already_is_refused_naming_the_slide_and_the_person(
    case, blocks, he, histo, supervisor
):
    slide = cut(histo, case, blocks[0])[0]
    stain(histo, case, slide)
    with pytest.raises(ValidationError) as caught:
        stain(supervisor, case, slide)
    message = caught.value.messages[0]
    assert "A1-1" in message and "stained already" in message and "histo-x" in message
    assert AuditEvent.objects.filter(action="slide.stained").count() == 1


def test_a_slide_checked_already_is_refused_naming_the_slide(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0])[0]
    done(histo, case, slide)
    with pytest.raises(ValidationError, match="A1-1 was recorded checked already"):
        check(histo, case, slide)
    assert AuditEvent.objects.filter(action="slide.checked").count() == 1


@pytest.mark.parametrize("call", [stain, check])
def test_a_rejected_slide_has_no_further_step(case, blocks, he, histo, call):
    slide = cut(histo, case, blocks[0])[0]
    stain(histo, case, slide)
    reject(histo, case, slide)
    before = state()
    with pytest.raises(ValidationError, match="A1-1 was rejected"):
        call(histo, case, slide)
    assert state() == before


# --- Typed boundaries ---------------------------------------------------------------------------


@pytest.mark.parametrize("service", [record_stained, record_checked])
@pytest.mark.parametrize(
    "bad",
    [
        "1",
        b"1",
        ["1"],
        [True],
        [1.0],
        [None],
        [0],
        [-1],
        [2**63],
        [],
        (),
        None,
        5,
        [1, 1],
    ],
)
def test_slides_are_typed_at_the_boundary(case, blocks, he, histo, service, bad):
    slide = cut(histo, case, blocks[0])[0]
    if bad == [1, 1]:
        bad = [slide.pk, slide.pk]
    before = state()
    with pytest.raises(ValidationError):
        service(actor=histo, case_id=case.pk, slides=bad)
    assert state() == before


@pytest.mark.parametrize("service", [record_stained, record_checked])
def test_a_generator_of_slides_is_read_once(case, blocks, he, histo, service):
    slide = cut(histo, case, blocks[0])[0]
    if service is record_checked:
        stain(histo, case, slide)
    made = service(actor=histo, case_id=case.pk, slides=(pk for pk in [slide.pk]))
    assert [s.pk for s in made] == [slide.pk]


@pytest.mark.parametrize("service", [record_stained, record_checked])
def test_more_than_two_hundred_slides_are_refused_and_two_hundred_are_not(
    case, blocks, he, histo, service
):
    with pytest.raises(ValidationError, match="at most 200"):
        service(actor=histo, case_id=case.pk, slides=list(range(1, 202)))
    with pytest.raises(ValidationError, match="not in this case"):
        service(actor=histo, case_id=case.pk, slides=list(range(1, 201)))


@pytest.mark.parametrize("service", [record_stained, record_checked])
@pytest.mark.parametrize("bad", ["1", True, 0, -1, None, 1.0])
def test_a_case_id_that_is_not_an_integer_id_is_refused(case, blocks, he, histo, service, bad):
    slide = cut(histo, case, blocks[0])[0]
    with pytest.raises(ValidationError):
        service(actor=histo, case_id=bad, slides=[slide.pk])


def test_slides_and_case_are_taken_as_instances_too(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0])[0]
    assert len(record_stained(actor=histo, case_id=case, slides=[slide])) == 1


# --- Rejecting ----------------------------------------------------------------------------------


@pytest.mark.parametrize("to_cut_again", [True, False])
def test_reject_records_who_when_why_and_whether_to_cut_again(
    case, blocks, he, histo, supervisor, patient, to_cut_again
):
    slide = cut(histo, case, blocks[0])[0]
    rejected = reject(supervisor, case, slide, to_cut_again=to_cut_again, reason="  Torn.  ")
    assert rejected.rejected_by_id == supervisor.pk and rejected.rejected_at is not None
    assert rejected.rejected_reason == "Torn." and rejected.to_cut_again is to_cut_again
    assert rejected.revision == 2
    event = AuditEvent.objects.get(action="slide.rejected")
    assert event.reason == "Torn." and event.object_id == str(slide.pk)
    assert event.after["to_cut_again"] is to_cut_again and event.after["slide"] == "A1-1"
    assert_no_patient(patient, "slide.rejected")


@pytest.mark.parametrize("earlier", ["cut", "stained", "checked"])
def test_a_slide_is_rejected_at_any_step_before_it_is_rejected(case, blocks, he, histo, earlier):
    slide = cut(histo, case, blocks[0])[0]
    if earlier != "cut":
        stain(histo, case, slide)
    if earlier == "checked":
        check(histo, case, slide)
    assert reject(histo, case, slide).rejected_at is not None


def test_an_unstained_slide_may_be_rejected(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0], kind="unstained")[0]
    assert reject(histo, case, slide).rejected_at is not None


def test_a_rejection_with_a_stale_revision_is_refused_saving_nothing(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0])[0]
    shown = slide.revision
    stain(histo, case, slide)
    before = state()
    with pytest.raises(ValidationError, match="changed by someone else") as caught:
        reject_slide(
            actor=histo,
            case_id=case.pk,
            slide_id=slide.pk,
            expected_revision=shown,
            reason="Torn.",
            to_cut_again=True,
        )
    assert "A1-1" in caught.value.messages[0] and "stained" in caught.value.messages[0]
    assert state() == before


def test_a_slide_rejected_already_is_refused_naming_the_person(case, blocks, he, histo, supervisor):
    slide = cut(histo, case, blocks[0])[0]
    reject(histo, case, slide)
    before = state()
    with pytest.raises(ValidationError, match="A1-1 was rejected already, by histo-x"):
        reject(supervisor, case, slide)
    assert state() == before


@pytest.mark.parametrize("reason", ["", "   ", None, 5, ["x"], "x" * 1001])
def test_a_rejection_needs_a_reason_of_text_within_the_limit(case, blocks, he, histo, reason):
    slide = cut(histo, case, blocks[0])[0]
    before = state()
    with pytest.raises(ValidationError) as caught:
        reject(histo, case, slide, reason=reason)
    assert "reason" in caught.value.message_dict
    assert state() == before


def test_a_reason_of_exactly_the_limit_is_kept_whole(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0])[0]
    assert len(reject(histo, case, slide, reason="x" * 1000).rejected_reason) == 1000


@pytest.mark.parametrize("flag", ["yes", "no", 1, 0, None, "", "True"])
def test_to_cut_again_must_be_a_real_boolean(case, blocks, he, histo, flag):
    slide = cut(histo, case, blocks[0])[0]
    before = state()
    with pytest.raises(ValidationError) as caught:
        reject(histo, case, slide, to_cut_again=flag)
    assert "to_cut_again" in caught.value.message_dict
    assert state() == before


@pytest.mark.parametrize("revision", ["2", True, 0, -1, None, 2.0, 2**31])
def test_expected_revision_must_be_a_whole_number_in_range(case, blocks, he, histo, revision):
    slide = cut(histo, case, blocks[0])[0]
    before = state()
    with pytest.raises(ValidationError) as caught:
        reject_slide(
            actor=histo,
            case_id=case.pk,
            slide_id=slide.pk,
            expected_revision=revision,
            reason="Torn.",
            to_cut_again=False,
        )
    assert "expected_revision" in caught.value.message_dict
    assert state() == before


@pytest.mark.parametrize("bad", ["1", True, 0, None, 1.5])
def test_a_slide_id_that_is_not_an_integer_id_is_refused_for_a_rejection(
    case, blocks, he, histo, bad
):
    cut(histo, case, blocks[0])
    with pytest.raises(ValidationError):
        reject_slide(
            actor=histo,
            case_id=case.pk,
            slide_id=bad,
            expected_revision=1,
            reason="Torn.",
            to_cut_again=True,
        )


# --- Cutting again -------------------------------------------------------------------------------


def test_cut_again_makes_a_recut_from_the_same_block_numbered_next(
    case, blocks, he, histo, patient
):
    first, _second = cut(histo, case, blocks[0], count=2)
    reject(histo, case, first)
    made = recut(histo, case, first)
    assert (made.block_id, made.number, made.kind) == (blocks[0].pk, 3, "recut")
    assert made.replaces_id == first.pk and made.part_id == first.part_id
    assert made.cut_by_id == histo.pk
    assert made.stain_revision_id == first.stain_revision_id
    assert made.stained_at is None and made.checked_at is None
    event = AuditEvent.objects.get(action="slide.cut_again")
    assert event.object_id == str(made.pk)
    assert event.after["replaces"] == first.pk and event.after["slide"] == "A1-3"
    assert not AuditEvent.objects.filter(action="slide.cut", object_id=str(made.pk)).exists()
    assert_no_patient(patient, "slide.cut_again")


@pytest.mark.parametrize("kind", ["initial", "level", "deeper", "recut"])
def test_a_stained_block_slide_is_cut_again_as_a_recut(case, blocks, he, histo, kind):
    slide = cut(histo, case, blocks[0], kind=kind)[0]
    reject(histo, case, slide)
    assert recut(histo, case, slide).kind == "recut"


def test_an_unstained_rejected_slide_is_cut_again_unstained_with_no_stain(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0], kind="unstained")[0]
    reject(histo, case, slide)
    with pytest.raises(ValidationError, match="no stain"):
        recut(histo, case, slide)
    made = recut(histo, case, slide, stain=None)
    assert made.kind == "unstained" and made.stain_revision_id is None
    assert made.replaces_id == slide.pk


@pytest.mark.parametrize("kind", ["touch", "smear"])
def test_a_part_preparation_is_cut_again_as_the_same_preparation(
    case, parts, blocks, he, histo, kind
):
    prepared = prepare_from_part(
        actor=histo,
        case_id=case.pk,
        part_id=parts[0].pk,
        first=1,
        count=1,
        kind=kind,
        stain=he.pk,
    )[0]
    reject(histo, case, prepared)
    made = cut_again(
        actor=histo, case_id=case.pk, slide_id=prepared.pk, first=2, stain=he.pk, stain_seen=1
    )
    assert (made.kind, made.block_id, made.part_id, made.number) == (kind, None, parts[0].pk, 2)
    assert made.replaces_id == prepared.pk
    assert AuditEvent.objects.get(action="slide.cut_again").after["slide"] == "A-2"


def test_replacement_kind_of_each_kind():
    assert replacement_kind("initial", True) == "recut"
    assert replacement_kind("unstained", True) == "unstained"
    assert replacement_kind("touch", False) == "touch"
    assert replacement_kind("smear", False) == "smear"


def test_cut_again_is_refused_for_a_slide_not_rejected(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0])[0]
    before = state()
    with pytest.raises(ValidationError, match="A1-1 is not a rejected slide to be cut again"):
        recut(histo, case, slide)
    assert state() == before


def test_cut_again_is_refused_for_a_rejection_not_to_cut_again(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0])[0]
    reject(histo, case, slide, to_cut_again=False)
    before = state()
    with pytest.raises(ValidationError, match="not a rejected slide to be cut again"):
        recut(histo, case, slide)
    assert state() == before


def test_a_slide_is_cut_again_once(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0])[0]
    reject(histo, case, slide)
    recut(histo, case, slide)
    before = state()
    with pytest.raises(ValidationError, match="A1-1 was cut again already, as A1-2"):
        recut(histo, case, slide, first=3)
    assert state() == before


def test_cut_again_is_refused_when_the_first_number_moved(case, blocks, he, histo, supervisor):
    slide = cut(histo, case, blocks[0])[0]
    reject(histo, case, slide)
    shown = 2
    cut(supervisor, case, blocks[0])  # someone cuts A1-2 meanwhile
    before = state()
    with pytest.raises(ValidationError, match="A1-3"):
        recut(histo, case, slide, first=shown)
    assert state() == before


def test_cut_again_is_refused_when_the_stain_changed_after_the_form_showed_it(
    case, blocks, he, histo, supervisor
):
    slide = cut(histo, case, blocks[0])[0]
    reject(histo, case, slide)
    seen = current_revision(he.pk).sequence
    update_stain(
        actor=supervisor,
        stain_id=he.pk,
        expected_revision=he.revision,
        reason="New note.",
        note="Keep the bath fresh.",
    )
    before = state()
    with pytest.raises(ValidationError, match="changed in the catalog"):
        recut(histo, case, slide, stain_seen=seen)
    assert state() == before
    made = recut(histo, case, slide, stain_seen=seen + 1)
    assert made.stain_revision.sequence == seen + 1


def test_cut_again_of_a_slide_of_another_case_is_refused(
    case, blocks, he, histo, accessioner, accession_args, assistant
):
    other = accession_case(actor=accessioner, **accession_args())
    foreign_block = gross(assistant, other, other.parts.get(), ["Foreign"])[0]
    foreign = cut(histo, other, foreign_block)[0]
    reject(histo, other, foreign)
    before = state()
    with pytest.raises(ValidationError, match="not in this case"):
        cut_again(actor=histo, case_id=case.pk, slide_id=foreign.pk, first=2, stain=he_id())
    assert state() == before


@pytest.mark.parametrize("first", ["2", True, 0, -1, None, 32768])
def test_cut_again_first_must_be_a_whole_number_in_range(case, blocks, he, histo, first):
    slide = cut(histo, case, blocks[0])[0]
    reject(histo, case, slide)
    with pytest.raises(ValidationError):
        recut(histo, case, slide, first=first)


def test_cut_again_needs_the_stain_for_a_stained_slide(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0])[0]
    reject(histo, case, slide)
    with pytest.raises(ValidationError, match="Choose the stain"):
        recut(histo, case, slide, stain=None)
    assert Slide.objects.count() == 1


# --- The case's status --------------------------------------------------------------------------


def test_a_case_with_a_part_not_grossed_is_not_in_histology_or_ready(case, blocks, he, histo):
    slides = [cut(histo, case, block)[0] for block in blocks]
    done(histo, case, *slides)
    assert status(histo, case) == "at_grossing"


def test_the_case_walks_from_in_histology_to_ready_for_review(case, blocks, b_blocks, he, histo):
    assert status(histo, case) == "in_histology"
    slides = [cut(histo, case, block)[0] for block in (*blocks, *b_blocks)]
    # Slides cut from A1 and A2 only: B1 has none yet.
    assert status(histo, case) == "in_histology"
    stain(histo, case, *slides)
    assert status(histo, case) == "in_histology"
    check(histo, case, slides[0], slides[1])
    assert status(histo, case) == "in_histology"
    check(histo, case, slides[2])
    assert status(histo, case) == "ready_for_review"


def test_a_block_without_a_slide_holds_the_case(case, blocks, b_blocks, he, histo):
    slides = [cut(histo, case, block)[0] for block in blocks]
    done(histo, case, *slides)
    assert status(histo, case) == "in_histology"
    done(histo, case, *cut(histo, case, b_blocks[0]))
    assert status(histo, case) == "ready_for_review"


def test_an_unstained_slide_does_not_hold_the_case(case, blocks, b_blocks, he, histo):
    stained = [cut(histo, case, block)[0] for block in (blocks[0], *b_blocks)]
    done(histo, case, *stained)
    cut(histo, case, blocks[1], kind="unstained")
    assert status(histo, case) == "ready_for_review"


def test_a_slide_to_stain_or_to_check_holds_the_case(ready, case, histo):
    extra = cut(histo, case, ready[0].block)[0]
    assert status(histo, case) == "in_histology"
    stain(histo, case, extra)
    assert status(histo, case) == "in_histology"
    check(histo, case, extra)
    assert status(histo, case) == "ready_for_review"


def test_a_rejection_not_to_cut_again_does_not_hold_the_case(ready, case, histo):
    reject(histo, case, ready[0], to_cut_again=False)
    assert status(histo, case) == "ready_for_review"


def test_a_rejection_to_cut_again_holds_the_case_until_the_new_slide_is_checked(ready, case, histo):
    reject(histo, case, ready[0], to_cut_again=True)
    assert status(histo, case) == "in_histology"
    made = recut(histo, case, ready[0])
    assert status(histo, case) == "in_histology"
    stain(histo, case, made)
    assert status(histo, case) == "in_histology"
    check(histo, case, made)
    assert status(histo, case) == "ready_for_review"


def test_a_gross_only_case_is_ready_once_grossed(case, parts, assistant, histo):
    gross(assistant, case, parts[0], [], submission="none")
    assert status(histo, case) == "at_grossing"
    gross(assistant, case, parts[1], [], submission="none")
    assert status(histo, case) == "ready_for_review"


def test_a_withdrawn_block_does_not_hold_the_case(case, blocks, b_blocks, he, histo, assistant):
    withdraw_block(
        actor=assistant, case_id=case.pk, block_id=blocks[1].pk, expected_revision=1, reason="x"
    )
    slides = [cut(histo, case, block)[0] for block in (blocks[0], *b_blocks)]
    done(histo, case, *slides)
    assert status(histo, case) == "ready_for_review"


# --- Sending back and marking ready again -------------------------------------------------------


def test_send_back_is_refused_unless_the_case_is_ready(
    case, blocks, b_blocks, he, histo, pathologist
):
    slide = cut(histo, case, blocks[0])[0]
    before = state()
    with pytest.raises(ValidationError, match="not ready for review"):
        send_back(
            actor=pathologist, case_id=case.pk, reason="Missing.", seen_send_backs=seen(case.pk)
        )
    assert state() == before
    assert slide.pk


def test_send_back_keeps_the_case_in_histology_though_its_slides_are_complete(
    ready, case, pathologist, histo
):
    found = send_back(
        actor=pathologist,
        case_id=case.pk,
        reason="Slide mislabelled.",
        seen_send_backs=seen(case.pk),
    )
    assert status(histo, case) == "in_histology"
    assert found.reason == "Slide mislabelled." and found.revision == 1
    rows = case_send_backs(histo, case.pk)
    assert [(r.pk, r.is_open, r.reason) for r in rows] == [(found.pk, True, "Slide mislabelled.")]


def test_send_back_twice_is_refused_naming_who_sent_it(ready, case, pathologist, supervisor):
    send_back(
        actor=pathologist,
        case_id=case.pk,
        reason="Slide mislabelled.",
        seen_send_backs=seen(case.pk),
    )
    before = state()
    with pytest.raises(ValidationError, match="sent back to histology already, by patho at") as c:
        send_back(actor=supervisor, case_id=case.pk, reason="Again.", seen_send_backs=seen(case.pk))
    assert c.value
    assert state() == before


@pytest.mark.parametrize("reason", ["", "  ", None, 5, "x" * 1001])
def test_send_back_needs_a_reason_of_text_within_the_limit(ready, case, pathologist, reason):
    before = state()
    with pytest.raises(ValidationError) as caught:
        send_back(actor=pathologist, case_id=case.pk, reason=reason, seen_send_backs=seen(case.pk))
    assert "reason" in caught.value.message_dict
    assert state() == before


def test_send_back_of_a_case_that_does_not_exist_is_refused(ready, pathologist):
    with pytest.raises(ValidationError):
        send_back(actor=pathologist, case_id=10**9, reason="x", seen_send_backs=seen(10**9))


def test_mark_ready_again_restores_the_case_and_writes_one_event(
    ready, case, pathologist, histo, patient
):
    found = send_back(
        actor=pathologist,
        case_id=case.pk,
        reason="Slide mislabelled.",
        seen_send_backs=seen(case.pk),
    )
    resolved = mark_ready_again(actor=histo, case_id=case.pk, send_back_id=found.pk)
    assert resolved.resolved_by_id == histo.pk and resolved.resolved_at is not None
    assert status(histo, case) == "ready_for_review"
    event = AuditEvent.objects.get(action="case.ready_again")
    assert event.object_id == str(found.pk) and event.actor_id == histo.pk
    assert event.before["resolved_at"] is None and event.after["resolved_at"]
    assert_no_patient(patient, "case.ready_again")


def test_mark_ready_again_is_refused_while_slides_are_incomplete(ready, case, pathologist, histo):
    found = send_back(
        actor=pathologist, case_id=case.pk, reason="Slide broken.", seen_send_backs=seen(case.pk)
    )
    reject(histo, case, ready[0])
    before = state()
    with pytest.raises(ValidationError, match="slides of this case are not complete"):
        mark_ready_again(actor=histo, case_id=case.pk, send_back_id=found.pk)
    assert state() == before
    assert status(histo, case) == "in_histology"
    made = recut(histo, case, ready[0])
    done(histo, case, made)
    mark_ready_again(actor=histo, case_id=case.pk, send_back_id=found.pk)
    assert status(histo, case) == "ready_for_review"


def test_mark_ready_again_with_a_resolved_send_back_is_refused(
    ready, case, pathologist, histo, supervisor
):
    old = send_back(
        actor=pathologist, case_id=case.pk, reason="First.", seen_send_backs=seen(case.pk)
    )
    mark_ready_again(actor=histo, case_id=case.pk, send_back_id=old.pk)
    new = send_back(
        actor=pathologist, case_id=case.pk, reason="Second.", seen_send_backs=seen(case.pk)
    )
    before = state()
    with pytest.raises(ValidationError, match="marked ready again already, by histo-x"):
        mark_ready_again(actor=supervisor, case_id=case.pk, send_back_id=old.pk)
    assert state() == before
    assert SendBack.objects.get(pk=new.pk).resolved_at is None
    assert status(histo, case) == "in_histology"


def test_mark_ready_again_with_an_unknown_or_foreign_send_back_is_refused(
    ready, case, pathologist, histo, accessioner, accession_args, assistant
):
    found = send_back(
        actor=pathologist, case_id=case.pk, reason="First.", seen_send_backs=seen(case.pk)
    )
    other = accession_case(actor=accessioner, **accession_args())
    before = state()
    for case_id, send_back_id in ((case.pk, found.pk + 10**6), (other.pk, found.pk)):
        with pytest.raises(ValidationError, match="not sent back"):
            mark_ready_again(actor=histo, case_id=case_id, send_back_id=send_back_id)
    assert state() == before


@pytest.mark.parametrize("bad", ["1", True, 0, -1, None, 1.0])
def test_send_back_id_is_typed(ready, case, pathologist, histo, bad):
    send_back(actor=pathologist, case_id=case.pk, reason="First.", seen_send_backs=seen(case.pk))
    with pytest.raises(ValidationError):
        mark_ready_again(actor=histo, case_id=case.pk, send_back_id=bad)


def test_a_case_may_be_sent_back_again_after_it_was_marked_ready(ready, case, pathologist, histo):
    for reason in ("First.", "Second."):
        found = send_back(
            actor=pathologist, case_id=case.pk, reason=reason, seen_send_backs=seen(case.pk)
        )
        mark_ready_again(actor=histo, case_id=case.pk, send_back_id=found.pk)
    assert SendBack.objects.filter(case=case).count() == 2
    assert AuditEvent.objects.filter(action="case.sent_back").count() == 2


# --- The queues ---------------------------------------------------------------------------------


def test_microtomy_queue_lists_a_block_with_a_slide_to_cut_again_until_it_is(
    case, blocks, b_blocks, he, histo
):
    def rows():
        return {row["block_pk"]: row for row in microtomy_queue(histo)}

    slide = cut(histo, case, blocks[0])[0]
    assert blocks[0].pk not in rows() and blocks[1].pk in rows()
    assert rows()[blocks[1].pk]["cut_again"] is False
    reject(histo, case, slide, to_cut_again=True)
    assert rows()[blocks[0].pk]["cut_again"] is True
    recut(histo, case, slide)
    assert blocks[0].pk not in rows()


def test_microtomy_queue_leaves_out_a_rejection_not_to_cut_again(case, blocks, he, histo):
    slide = cut(histo, case, blocks[0])[0]
    reject(histo, case, slide, to_cut_again=False)
    assert blocks[0].pk not in {row["block_pk"] for row in microtomy_queue(histo)}


def queue_row(user, case):
    return next((row for row in staining_queue(user) if row["case_pk"] == case.pk), None)


def test_staining_queue_counts_slides_to_stain_check_and_cut_again(
    case, blocks, b_blocks, he, histo
):
    assert queue_row(histo, case) is None
    slides = cut(histo, case, blocks[0], count=3)
    cut(histo, case, blocks[1], kind="unstained")
    row = queue_row(histo, case)
    assert (row["to_stain"], row["to_check"], row["to_cut_again"], row["sent_back"]) == (
        3,
        0,
        0,
        False,
    )
    stain(histo, case, slides[0], slides[1])
    row = queue_row(histo, case)
    assert (row["to_stain"], row["to_check"]) == (1, 2)
    reject(histo, case, slides[2], to_cut_again=True)
    row = queue_row(histo, case)
    assert (row["to_stain"], row["to_check"], row["to_cut_again"]) == (0, 2, 1)
    assert row["case_number"] == case.number


def test_staining_queue_drops_a_ready_case_and_keeps_a_case_sent_back(
    ready, case, pathologist, histo
):
    assert queue_row(histo, case) is None
    send_back(
        actor=pathologist,
        case_id=case.pk,
        reason="Slide mislabelled.",
        seen_send_backs=seen(case.pk),
    )
    row = queue_row(histo, case)
    assert row["sent_back"] is True
    assert (row["to_stain"], row["to_check"], row["to_cut_again"]) == (0, 0, 0)


def test_staining_queue_is_refused_to_a_portal_account(actors):
    with pytest.raises(PermissionDenied):
        staining_queue(actors["portal"])


def test_staining_queue_rows_carry_no_patient(case, blocks, he, histo):
    cut(histo, case, blocks[0])
    assert all("patient" not in key for key in queue_row(histo, case))


# --- What the page reads ------------------------------------------------------------------------


def test_case_slides_gives_each_slide_its_step_and_links(case, blocks, he, histo):
    unstained = cut(histo, case, blocks[1], kind="unstained")[0]
    fresh, staining, checked, rejected, again, lost = cut(histo, case, blocks[0], count=6)
    stain(histo, case, staining, checked)
    check(histo, case, checked)
    reject(histo, case, rejected, to_cut_again=False)
    reject(histo, case, again, to_cut_again=True)
    reject(histo, case, lost, to_cut_again=True)
    made = recut(histo, case, lost)
    rows = {row.pk: row for row in case_slides(histo, case.pk)}
    assert rows[fresh.pk].step == "Cut, to stain" and rows[fresh.pk].to_stain
    assert rows[staining.pk].step == "Stained, to check" and rows[staining.pk].to_check
    assert rows[checked.pk].step == "Checked"
    assert rows[rejected.pk].step == "Rejected, not cut again"
    assert rows[again.pk].step == "Rejected, to cut again" and rows[again.pk].awaiting_cut_again
    assert rows[lost.pk].step == "Rejected, cut again as A1-7"
    assert rows[made.pk].replaces == "A1-6" and rows[lost.pk].replaced_by == "A1-7"
    assert rows[unstained.pk].step == "Unstained, kept in histology"
    assert not rows[unstained.pk].to_stain and not rows[unstained.pk].to_check
    assert rows[checked.pk].checked_by == "histo-x" and rows[checked.pk].label.endswith("A1-3")


def test_slide_by_identifier_takes_the_code_or_the_label_in_any_case(case, blocks, he, histo):
    cut(histo, case, blocks[0], count=2)
    rows = case_slides(histo, case.pk)
    for text in ("A1-2", "a1-2", f" {case.number}-A1-2 ", f"{case.number.lower()}-a1-2"):
        row, problem = slide_by_identifier(rows, case.number, text)
        assert problem is None and row.code == "A1-2"
    for text in ("", "  ", "A1-9", "A1", f"{case.number}-A1-9"):
        row, problem = slide_by_identifier(rows, case.number, text)
        assert row is None and problem
    row, problem = slide_by_identifier(rows, case.number, "S26-999999-A1-1")
    assert row is None and "not a slide of this case" in problem
