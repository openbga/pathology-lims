"""Cutting slides and making preparations (histology.microtomy): numbering, the whole-case cut,
refusals, roles and audit. Only unstained slides exist until the stain catalog lands."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from core.models import AuditEvent
from histology.microtomy import Cut, cut_slides, prepare_from_part
from histology.models import Block, Slide
from histology.services import gross_part, withdraw_block
from histology.tests.helpers import accession_case

pytestmark = pytest.mark.django_db


@pytest.fixture
def blocks(grossed, parts):
    return list(Block.objects.filter(part=parts[0]).order_by("number"))


@pytest.fixture
def b_blocks(assistant, case, parts, grossed):
    """Part B grossed with two blocks (B1, B2)."""
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=parts[1].pk,
        description="Received in formalin.",
        submission="entire",
        tissue_kept=False,
        blocks=["One", "Two"],
    )
    return list(Block.objects.filter(part=parts[1]).order_by("number"))


def cut(actor, case, *cuts, kind="unstained"):
    return cut_slides(actor=actor, case_id=case.pk, cuts=list(cuts), kind=kind)


def numbers(block):
    return list(block.slides.order_by("number").values_list("number", flat=True))


# --- Numbering ----------------------------------------------------------------------------------


def test_numbers_run_from_one_per_block_and_continue(histotechnologist, case, blocks):
    made = cut(histotechnologist, case, Cut(blocks[0].pk, 1, 3), Cut(blocks[1].pk, 1, 2))
    assert [(s.block_id, s.number) for s in made] == [
        *[(blocks[0].pk, n) for n in (1, 2, 3)],
        *[(blocks[1].pk, n) for n in (1, 2)],
    ]
    cut(histotechnologist, case, Cut(blocks[0].pk, 4, 2))
    assert numbers(blocks[0]) == [1, 2, 3, 4, 5]
    assert numbers(blocks[1]) == [1, 2]
    assert all(s.kind == "unstained" and s.part_id == blocks[0].part_id for s in made)


def test_a_number_is_never_reused(histotechnologist, case, blocks):
    cut(histotechnologist, case, Cut(blocks[0].pk, 1, 2))
    with pytest.raises(ValidationError):
        cut(histotechnologist, case, Cut(blocks[0].pk, 2, 1))
    with pytest.raises(ValidationError):
        cut(histotechnologist, case, Cut(blocks[0].pk, 1, 1))
    assert numbers(blocks[0]) == [1, 2]


def test_whole_case_cut_is_ordered_by_part_then_block(histotechnologist, case, blocks, b_blocks):
    made = cut(
        histotechnologist,
        case,
        Cut(b_blocks[1].pk, 1, 1),
        Cut(blocks[1].pk, 1, 1),
        Cut(b_blocks[0].pk, 1, 1),
        Cut(blocks[0].pk, 1, 1),
    )
    assert [s.block_id for s in made] == [
        blocks[0].pk,
        blocks[1].pk,
        b_blocks[0].pk,
        b_blocks[1].pk,
    ]
    assert Slide.objects.count() == 4


def test_count_zero_leaves_a_block_out(histotechnologist, case, blocks):
    made = cut(histotechnologist, case, Cut(blocks[0].pk, 1, 0), Cut(blocks[1].pk, 1, 2))
    assert len(made) == 2 and numbers(blocks[0]) == []


def test_all_zero_is_refused(histotechnologist, case, blocks):
    with pytest.raises(ValidationError, match="at least one"):
        cut(histotechnologist, case, Cut(blocks[0].pk, 1, 0), Cut(blocks[1].pk, 1, 0))
    with pytest.raises(ValidationError):
        cut(histotechnologist, case)
    assert not Slide.objects.exists()


def test_the_same_block_twice_is_refused(histotechnologist, case, blocks):
    with pytest.raises(ValidationError, match="once"):
        cut(histotechnologist, case, Cut(blocks[0].pk, 1, 1), Cut(blocks[0].pk, 1, 1))
    assert not Slide.objects.exists()


def test_count_over_fifty_is_refused_and_fifty_allowed(histotechnologist, case, blocks):
    with pytest.raises(ValidationError):
        cut(histotechnologist, case, Cut(blocks[0].pk, 1, 51))
    assert not Slide.objects.exists()
    assert len(cut(histotechnologist, case, Cut(blocks[0].pk, 1, 50))) == 50


def test_stale_first_is_refused_naming_the_new_next_code(histotechnologist, case, blocks):
    cut(histotechnologist, case, Cut(blocks[0].pk, 1, 1))
    with pytest.raises(ValidationError, match="A1-2"):
        cut(histotechnologist, case, Cut(blocks[1].pk, 1, 1), Cut(blocks[0].pk, 1, 1))
    # Nothing of the refused call was saved, not even the block that was right.
    assert numbers(blocks[0]) == [1] and numbers(blocks[1]) == []
    assert AuditEvent.objects.filter(action="slide.cut").count() == 1


# --- Refusals -----------------------------------------------------------------------------------


def test_a_block_of_another_case_is_refused(
    histotechnologist, accessioner, accession_args, case, blocks
):
    other = accession_case(actor=accessioner, **accession_args())
    with pytest.raises(ValidationError, match="not in this case"):
        cut(histotechnologist, other, Cut(blocks[0].pk, 1, 1))
    with pytest.raises(ValidationError, match="not in this case"):
        cut(histotechnologist, case, Cut(blocks[0].pk, 1, 1), Cut(blocks[1].pk + 10**6, 1, 1))
    assert not Slide.objects.exists()


def test_a_withdrawn_block_is_refused(histotechnologist, assistant, case, blocks):
    withdraw_block(
        actor=assistant, case_id=case.pk, block_id=blocks[1].pk, expected_revision=1, reason="x"
    )
    with pytest.raises(ValidationError, match="A2 was withdrawn"):
        cut(histotechnologist, case, Cut(blocks[0].pk, 1, 1), Cut(blocks[1].pk, 1, 1))
    assert not Slide.objects.exists()


def test_a_nonexistent_case_is_refused(histotechnologist, blocks, he):
    # A block that exists but names no such case: refused as not found. Doubtful: the message is
    # "not in this case" rather than NO_CASE ("This case is not available."), which cut_slides
    # never reaches because the block lookup comes first.
    with pytest.raises(ValidationError, match="not in this case|not available"):
        cut_slides(
            actor=histotechnologist,
            case_id=10**9,
            cuts=[Cut(blocks[0].pk, 1, 1)],
            kind="unstained",
        )
    with pytest.raises(ValidationError, match="This case is not available."):
        prepare_from_part(
            actor=histotechnologist,
            case_id=10**9,
            part_id=blocks[0].part_id,
            first=1,
            count=1,
            kind="touch",
            stain=he.pk,
        )
    assert not Slide.objects.exists()


@pytest.mark.parametrize("case_id", ["1", True, 0, -1, None, 1.0])
def test_a_case_id_that_is_not_an_integer_id_is_refused(histotechnologist, blocks, case_id):
    with pytest.raises(ValidationError):
        cut_slides(
            actor=histotechnologist,
            case_id=case_id,
            cuts=[Cut(blocks[0].pk, 1, 1)],
            kind="unstained",
        )


@pytest.mark.parametrize("make", [str, bool, lambda b: b.part, lambda b: None, float])
def test_a_block_id_that_is_not_an_integer_id_is_refused(histotechnologist, case, blocks, make):
    value = make(blocks[0].pk) if make in (str, float) else make(blocks[0])
    if make is bool:
        value = True
    with pytest.raises(ValidationError):
        cut(histotechnologist, case, Cut(value, 1, 1))
    assert not Slide.objects.exists()


def test_a_case_instance_is_taken_by_its_id(histotechnologist, case, blocks):
    assert (
        len(
            cut_slides(
                actor=histotechnologist, case_id=case, cuts=[Cut(blocks[0], 1, 1)], kind="unstained"
            )
        )
        == 1
    )


def test_another_model_instance_as_case_id_is_refused(histotechnologist, case, blocks, parts):
    with pytest.raises(ValidationError):
        cut_slides(
            actor=histotechnologist,
            case_id=parts[0],
            cuts=[Cut(blocks[0].pk, 1, 1)],
            kind="unstained",
        )


@pytest.mark.parametrize("bad", [1, "1", (1, 1, 1), {"block": 1}, None])
def test_an_item_that_is_not_a_cut_is_refused(histotechnologist, case, blocks, bad):
    with pytest.raises(ValidationError):
        cut_slides(actor=histotechnologist, case_id=case.pk, cuts=[bad], kind="unstained")
    with pytest.raises(ValidationError):
        cut_slides(actor=histotechnologist, case_id=case.pk, cuts="A1", kind="unstained")
    assert not Slide.objects.exists()


@pytest.mark.parametrize("kind", ["touch", "smear", "nonsense", "", None, 5])
def test_a_kind_that_is_not_a_block_kind_is_refused(histotechnologist, case, blocks, kind):
    with pytest.raises(ValidationError):
        cut(histotechnologist, case, Cut(blocks[0].pk, 1, 1), kind=kind)
    assert not Slide.objects.exists()


@pytest.mark.parametrize("kind", ["initial", "level", "deeper", "recut"])
def test_stained_kinds_wait_for_the_stain(histotechnologist, case, blocks, kind):
    with pytest.raises(ValidationError, match="Choose the stain"):
        cut(histotechnologist, case, Cut(blocks[0].pk, 1, 1), kind=kind)
    assert not Slide.objects.exists()


def test_an_unstained_slide_takes_no_stain(histotechnologist, case, blocks):
    with pytest.raises(ValidationError, match="no stain"):
        cut_slides(
            actor=histotechnologist,
            case_id=case.pk,
            cuts=[Cut(blocks[0].pk, 1, 1)],
            kind="unstained",
            stain=1,
        )


@pytest.mark.parametrize("first", [0, -1, "1", True, 32768])
def test_first_and_count_must_be_whole_numbers_in_range(histotechnologist, case, blocks, first):
    with pytest.raises(ValidationError):
        cut(histotechnologist, case, Cut(blocks[0].pk, first, 1))
    with pytest.raises(ValidationError):
        cut(histotechnologist, case, Cut(blocks[0].pk, 1, first if first != 0 else -1))


# --- Preparations from a part -------------------------------------------------------------------


def prepare(actor, case, part, **changes):
    from catalog.models import Stain

    stain = Stain.objects.filter(code="HE").values_list("pk", flat=True).first()
    args = {"first": 1, "count": 1, "kind": "touch", "stain": stain} | changes
    return prepare_from_part(actor=actor, case_id=case.pk, part_id=part.pk, **args)


def test_preparations_need_the_stain_and_the_right_kind(histotechnologist, case, parts, blocks):
    with pytest.raises(ValidationError, match="Choose the stain"):
        prepare(histotechnologist, case, parts[0], stain=None)
    with pytest.raises(ValidationError, match="Choose the stain"):
        prepare(histotechnologist, case, parts[0], kind="smear", stain=None)
    for kind in ("unstained", "initial", "nonsense"):
        with pytest.raises(ValidationError, match="kind"):
            prepare(histotechnologist, case, parts[0], kind=kind)
    assert not Slide.objects.exists()


def test_a_part_of_another_case_is_refused_for_a_preparation(
    histotechnologist, accessioner, accession_args, case, parts, he
):
    other = accession_case(actor=accessioner, **accession_args())
    with pytest.raises(ValidationError, match="not in this case"):
        prepare(histotechnologist, other, parts[0])
    assert not Slide.objects.exists()


def test_a_stale_first_is_refused_for_a_preparation(histotechnologist, case, parts, he):
    with pytest.raises(ValidationError, match="A-1, not A-2"):
        prepare(histotechnologist, case, parts[0], first=2)
    assert not Slide.objects.exists()


def test_a_preparation_count_over_fifty_is_refused(histotechnologist, case, parts, he):
    with pytest.raises(ValidationError):
        prepare(histotechnologist, case, parts[0], count=51)


def test_preparations_are_refused_to_other_roles(assistant, case, parts, he):
    with pytest.raises(PermissionDenied):
        prepare(assistant, case, parts[0])


# --- Roles --------------------------------------------------------------------------------------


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
        "inactive": make_user("gone-x", "histotechnologist", is_active=False),
        "no_roles": make_user("none-x"),
    }


@pytest.mark.parametrize("name", ["histotechnologist", "supervisor", "admin"])
def test_cutting_roles_cut_and_are_recorded(actors, name, case, blocks):
    actor = actors[name]
    made = cut(actor, case, Cut(blocks[0].pk, 1, 2))
    assert [s.cut_by_id for s in made] == [actor.pk, actor.pk]
    events = AuditEvent.objects.filter(action="slide.cut").order_by("occurred_at")
    assert [e.actor_id for e in events] == [actor.pk, actor.pk]
    assert sorted(e.object_id for e in events) == sorted(str(s.pk) for s in made)
    assert all(e.object_type == "histology.slide" for e in events)
    assert sorted(e.after["slide"] for e in events) == ["A1-1", "A1-2"]


@pytest.mark.parametrize(
    "name",
    [
        "pathologist",
        "pathologists_assistant",
        "client_services",
        "billing",
        "portal",
        "inactive",
        "no_roles",
    ],
)
def test_other_accounts_are_refused(actors, name, case, blocks):
    with pytest.raises(PermissionDenied):
        cut(actors[name], case, Cut(blocks[0].pk, 1, 1))
    assert not Slide.objects.exists()
    assert not AuditEvent.objects.filter(action="slide.cut").exists()


def test_an_account_that_is_not_saved_is_refused(case, blocks, django_user_model):
    with pytest.raises(PermissionDenied):
        cut(django_user_model(username="nobody"), case, Cut(blocks[0].pk, 1, 1))


# --- Withdrawing a block ------------------------------------------------------------------------


def test_a_block_with_slides_cannot_be_withdrawn_one_without_can(
    histotechnologist, assistant, case, blocks
):
    cut(histotechnologist, case, Cut(blocks[0].pk, 1, 1))
    with pytest.raises(ValidationError, match="slides cut from it"):
        withdraw_block(
            actor=assistant, case_id=case.pk, block_id=blocks[0].pk, expected_revision=1, reason="x"
        )
    blocks[0].refresh_from_db()
    assert blocks[0].withdrawn_at is None
    withdraw_block(
        actor=assistant, case_id=case.pk, block_id=blocks[1].pk, expected_revision=1, reason="x"
    )
    blocks[1].refresh_from_db()
    assert blocks[1].withdrawn_at is not None
