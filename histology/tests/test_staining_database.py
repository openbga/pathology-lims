"""The database rules of staining, checking, rejecting, cutting again and sending a case back
(migrations 0005 and 0006), whatever changes the rows. Setup writes the states directly with
queryset updates, as no service path is needed to prove what the database refuses."""

from datetime import timedelta

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from catalog.models import StainRevision
from histology.microtomy import Cut, cut_slides
from histology.models import Block, SendBack, Slide
from histology.tests.helpers import accession_case

pytestmark = pytest.mark.django_db


@pytest.fixture
def blocks(grossed, parts):
    return list(Block.objects.filter(part=parts[0]).order_by("number"))


@pytest.fixture
def slides(histotechnologist, case, blocks, he):
    """Slides A1-1 and A1-2 (initial, HE) and A2-1 (unstained), all as cut."""
    stain = he.pk
    cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(blocks[0].pk, 1, 2)],
        kind="initial",
        stain=stain,
    )
    cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(blocks[1].pk, 1, 1)], kind="unstained"
    )
    return list(Slide.objects.order_by("block__number", "number"))


@pytest.fixture
def slide(slides):
    return slides[0]


@pytest.fixture
def unstained(slides):
    return slides[2]


def revision_of(he):
    return StainRevision.objects.filter(stain=he).order_by("-sequence").first()


def refused(match, call, error=DatabaseError):
    with pytest.raises(error, match=match), transaction.atomic():
        call()


def update(pk, **changes):
    return Slide.objects.filter(pk=pk).update(**changes)


def stained(slide, user):
    update(slide.pk, stained_at=timezone.now(), stained_by=user)


def checked(slide, user):
    stained(slide, user)
    update(slide.pk, checked_at=timezone.now(), checked_by=user)


def rejected(slide, user, *, to_cut_again=True, reason="Folded section."):
    update(
        slide.pk,
        rejected_at=timezone.now(),
        rejected_by=user,
        rejected_reason=reason,
        to_cut_again=to_cut_again,
    )


def new_slide(slide, he, user, *, number=3, **extra):
    """A slide inserted in the block of `slide` as the next number."""
    return Slide.objects.create(
        part_id=slide.part_id,
        block_id=slide.block_id,
        number=number,
        kind="recut",
        stain_revision=revision_of(he),
        cut_by=user,
        **extra,
    )


# --- A slide is saved as cut --------------------------------------------------------------------


@pytest.mark.parametrize(
    "step",
    [
        "stained_at",
        "stained_by",
        "checked_at",
        "checked_by",
        "rejected_at",
        "rejected_by",
    ],
)
def test_a_slide_inserted_with_a_step_recorded_is_refused(slide, he, histotechnologist, step):
    value = timezone.now() if step.endswith("_at") else histotechnologist
    refused("saved as cut", lambda: new_slide(slide, he, histotechnologist, **{step: value}))
    assert Slide.objects.count() == 3


def test_a_slide_inserted_by_raw_sql_with_a_step_recorded_is_refused(slide, he, histotechnologist):
    sql = (
        "INSERT INTO histology_slide (part_id, block_id, number, kind, cut_at, cut_by_id, "
        "revision, stain_revision_id, stained_at, stained_by_id, to_cut_again, rejected_reason) "
        "VALUES (%s, %s, 3, 'recut', now(), %s, 1, %s, now(), %s, false, '')"
    )

    def insert():
        with connection.cursor() as cursor:
            cursor.execute(
                sql,
                [
                    slide.part_id,
                    slide.block_id,
                    histotechnologist.pk,
                    revision_of(he).pk,
                    histotechnologist.pk,
                ],
            )

    refused("saved as cut", insert)
    assert Slide.objects.count() == 3


def test_a_slide_is_inserted_as_cut(slide, he, histotechnologist):
    made = new_slide(slide, he, histotechnologist)
    made.refresh_from_db()
    assert made.stained_at is None and made.rejected_at is None and made.replaces_id is None


def test_a_raw_insert_that_leaves_out_the_rejection_columns_is_a_slide_with_no_step(
    slide, he, histotechnologist
):
    sql = (
        "INSERT INTO histology_slide (part_id, block_id, number, kind, cut_at, cut_by_id, "
        "revision, stain_revision_id) VALUES (%s, %s, 3, 'recut', now(), %s, 1, %s)"
    )
    with connection.cursor() as cursor:
        cursor.execute(
            sql, [slide.part_id, slide.block_id, histotechnologist.pk, revision_of(he).pk]
        )
    made = Slide.objects.get(number=3, block_id=slide.block_id)
    assert made.rejected_reason == "" and made.to_cut_again is False
    assert made.rejected_at is None and made.stained_at is None and made.checked_at is None


# --- Each step is kept as recorded --------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"stained_at": None, "stained_by": None},
        {"stained_at": timezone.now() + timedelta(days=1)},
        {"stained_by": "other"},
    ],
)
def test_a_slide_stays_stained_as_recorded(slide, histotechnologist, supervisor, changes):
    stained(slide, histotechnologist)
    changes = {k: (supervisor if v == "other" else v) for k, v in changes.items()}
    refused("stays stained as recorded", lambda: update(slide.pk, **changes))
    slide.refresh_from_db()
    assert slide.stained_by_id == histotechnologist.pk


@pytest.mark.parametrize(
    "changes",
    [
        {"checked_at": None, "checked_by": None},
        {"checked_at": timezone.now() + timedelta(days=1)},
        {"checked_by": "other"},
    ],
)
def test_a_slide_stays_checked_as_recorded(slide, histotechnologist, supervisor, changes):
    checked(slide, histotechnologist)
    changes = {k: (supervisor if v == "other" else v) for k, v in changes.items()}
    refused("stays checked as recorded", lambda: update(slide.pk, **changes))
    slide.refresh_from_db()
    assert slide.checked_by_id == histotechnologist.pk


@pytest.mark.parametrize(
    "changes",
    [
        {"rejected_at": None, "rejected_by": None, "rejected_reason": "", "to_cut_again": False},
        {"rejected_at": timezone.now() + timedelta(days=1)},
        {"rejected_by": "other"},
        {"rejected_reason": "Another reason."},
        {"to_cut_again": False},
    ],
)
def test_a_slide_stays_rejected_as_recorded(slide, histotechnologist, supervisor, changes):
    rejected(slide, histotechnologist, to_cut_again=True)
    changes = {k: (supervisor if v == "other" else v) for k, v in changes.items()}
    refused("stays rejected as recorded", lambda: update(slide.pk, **changes))
    slide.refresh_from_db()
    assert slide.rejected_by_id == histotechnologist.pk and slide.to_cut_again is True


def test_a_stained_or_checked_slide_may_still_be_rejected_and_its_revision_changes(
    slide, histotechnologist
):
    checked(slide, histotechnologist)
    rejected(slide, histotechnologist)
    update(slide.pk, revision=5)
    slide.refresh_from_db()
    assert slide.rejected_at is not None and slide.revision == 5


def test_a_slide_stained_then_checked_in_two_steps_is_accepted(slide, histotechnologist):
    stained(slide, histotechnologist)
    update(slide.pk, checked_at=timezone.now(), checked_by=histotechnologist)
    slide.refresh_from_db()
    assert slide.checked_at is not None and slide.stained_at is not None


@pytest.mark.parametrize("step", ["stained", "checked"])
def test_a_rejected_slide_is_not_stained_or_checked_afterwards(slide, histotechnologist, step):
    if step == "checked":
        stained(slide, histotechnologist)
        rejected(slide, histotechnologist)
        changes = {"checked_at": timezone.now(), "checked_by": histotechnologist}
    else:
        rejected(slide, histotechnologist)
        changes = {"stained_at": timezone.now(), "stained_by": histotechnologist}
    refused(
        "rejected slide is not stained or checked afterwards", lambda: update(slide.pk, **changes)
    )
    slide.refresh_from_db()
    assert slide.checked_at is None
    assert (slide.stained_at is None) is (step == "stained")


# --- A slide cut again --------------------------------------------------------------------------


def test_a_slide_is_cut_again_in_place_of_a_rejected_slide_to_cut_again(
    slide, he, histotechnologist
):
    rejected(slide, histotechnologist, to_cut_again=True)
    made = new_slide(slide, he, histotechnologist, replaces=slide)
    assert made.replaces_id == slide.pk and slide.replacement == made


def test_a_slide_cannot_replace_a_slide_not_rejected(slide, he, histotechnologist):
    refused(
        "only in place of a rejected slide to cut again",
        lambda: new_slide(slide, he, histotechnologist, replaces=slide),
    )
    stained(slide, histotechnologist)
    refused(
        "only in place of a rejected slide to cut again",
        lambda: new_slide(slide, he, histotechnologist, replaces=slide),
    )
    assert Slide.objects.count() == 3


def test_a_slide_cannot_replace_a_rejection_not_to_cut_again(slide, he, histotechnologist):
    rejected(slide, histotechnologist, to_cut_again=False)
    refused(
        "only in place of a rejected slide to cut again",
        lambda: new_slide(slide, he, histotechnologist, replaces=slide),
    )


def test_a_slide_cannot_replace_a_slide_of_another_block(slides, unstained, he, histotechnologist):
    first = slides[0]
    rejected(first, histotechnologist, to_cut_again=True)
    other_block = Slide(part_id=first.part_id, block_id=unstained.block_id)
    refused(
        "comes from the block or part",
        lambda: new_slide(other_block, he, histotechnologist, number=2, replaces=first),
    )


def test_a_part_slide_cannot_replace_a_block_slide(parts, slide, he, histotechnologist):
    rejected(slide, histotechnologist, to_cut_again=True)
    refused(
        "comes from the block or part",
        lambda: Slide.objects.create(
            part_id=slide.part_id,
            block=None,
            number=1,
            kind="touch",
            stain_revision=revision_of(he),
            cut_by=histotechnologist,
            replaces=slide,
        ),
    )


def test_a_slide_cannot_replace_a_slide_of_another_part(
    parts, slide, he, histotechnologist, assistant, case
):
    from histology.services import gross_part

    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=parts[1].pk,
        description="Received in formalin.",
        submission="entire",
        tissue_kept=False,
        blocks=["One"],
    )
    b_block = Block.objects.get(part=parts[1])
    rejected(slide, histotechnologist, to_cut_again=True)
    refused(
        "comes from the block or part",
        lambda: Slide.objects.create(
            part_id=parts[1].pk,
            block=b_block,
            number=1,
            kind="recut",
            stain_revision=revision_of(he),
            cut_by=histotechnologist,
            replaces=slide,
        ),
    )


def test_a_slide_cannot_replace_a_slide_that_does_not_exist(slide, he, histotechnologist):
    refused(None, lambda: new_slide(slide, he, histotechnologist, replaces_id=10**9))


def test_a_slide_is_replaced_once(slide, he, histotechnologist):
    rejected(slide, histotechnologist, to_cut_again=True)
    new_slide(slide, he, histotechnologist, replaces=slide)
    refused(
        "unique|duplicate",
        lambda: new_slide(slide, he, histotechnologist, number=4, replaces=slide),
        IntegrityError,
    )


@pytest.mark.parametrize("change", ["clear", "other", "set"])
def test_what_a_slide_replaces_cannot_change(slides, he, histotechnologist, change):
    first, second = slides[0], slides[1]
    rejected(first, histotechnologist, to_cut_again=True)
    rejected(second, histotechnologist, to_cut_again=True)
    made = new_slide(first, he, histotechnologist, replaces=first)
    plain = new_slide(first, he, histotechnologist, number=4)
    if change == "clear":
        target, changes = made, {"replaces": None}
    elif change == "other":
        target, changes = made, {"replaces": second}
    else:
        target, changes = plain, {"replaces": second}
    refused("keeps the slide it replaces", lambda: update(target.pk, **changes))
    target.refresh_from_db()
    assert target.replaces_id == (first.pk if change != "set" else None)


# --- Consistency between a slide's columns ------------------------------------------------------


def test_an_unstained_slide_is_not_stained(unstained, histotechnologist):
    refused(
        "slide_unstained_not_stained",
        lambda: update(unstained.pk, stained_at=timezone.now(), stained_by=histotechnologist),
        IntegrityError,
    )
    unstained.refresh_from_db()
    assert unstained.stained_at is None


def test_an_unstained_slide_may_be_rejected(unstained, histotechnologist):
    rejected(unstained, histotechnologist)
    unstained.refresh_from_db()
    assert unstained.rejected_at is not None


def test_a_slide_is_checked_only_once_stained(slide, histotechnologist):
    refused(
        "slide_checked_once_stained",
        lambda: update(slide.pk, checked_at=timezone.now(), checked_by=histotechnologist),
        IntegrityError,
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"stained_at": "now"},
        {"stained_by": "user"},
    ],
)
def test_stained_is_recorded_with_who_and_when_or_not_at_all(slide, histotechnologist, changes):
    changes = {k: timezone.now() if v == "now" else histotechnologist for k, v in changes.items()}
    refused("slide_stained_whole", lambda: update(slide.pk, **changes), IntegrityError)


@pytest.mark.parametrize("which", ["checked_at", "checked_by"])
def test_checked_is_recorded_with_who_and_when_or_not_at_all(slide, histotechnologist, which):
    stained(slide, histotechnologist)
    value = timezone.now() if which == "checked_at" else histotechnologist
    refused("slide_checked_whole", lambda: update(slide.pk, **{which: value}), IntegrityError)


@pytest.mark.parametrize(
    "changes",
    [
        {"rejected_at": "now", "rejected_by": "user", "rejected_reason": ""},
        {"rejected_at": "now", "rejected_reason": "Torn."},
        {"rejected_by": "user", "rejected_reason": "Torn."},
        {"rejected_reason": "Torn."},
        {"to_cut_again": True},
    ],
)
def test_rejected_is_recorded_whole_or_not_at_all(slide, histotechnologist, changes):
    values = {
        key: {"now": timezone.now(), "user": histotechnologist}.get(value, value)
        for key, value in changes.items()
    }
    refused("slide_rejected_whole", lambda: update(slide.pk, **values), IntegrityError)
    slide.refresh_from_db()
    assert slide.rejected_at is None and slide.to_cut_again is False


def test_a_rejection_not_to_cut_again_is_accepted(slide, histotechnologist):
    rejected(slide, histotechnologist, to_cut_again=False)
    slide.refresh_from_db()
    assert slide.rejected_at is not None and slide.to_cut_again is False


# --- Sending a case back ------------------------------------------------------------------------


@pytest.fixture
def other_case(accessioner, accession_args, case):
    return accession_case(actor=accessioner, **accession_args())


@pytest.fixture
def sent_back(case, pathologist):
    return SendBack.objects.create(case=case, sent_by=pathologist, reason="Slide mislabelled.")


def resolve(found, user):
    return SendBack.objects.filter(pk=found.pk).update(resolved_at=timezone.now(), resolved_by=user)


def test_a_send_back_is_inserted_open(case, pathologist, sent_back):
    sent_back.refresh_from_db()
    assert sent_back.resolved_at is None and sent_back.revision == 1


@pytest.mark.parametrize("which", ["resolved_at", "resolved_by", "both"])
def test_a_send_back_inserted_resolved_is_refused(case, pathologist, histotechnologist, which):
    extra = {}
    if which in ("resolved_at", "both"):
        extra["resolved_at"] = timezone.now()
    if which in ("resolved_by", "both"):
        extra["resolved_by"] = histotechnologist
    refused(
        "sent back open",
        lambda: SendBack.objects.create(case=case, sent_by=pathologist, reason="x", **extra),
    )
    assert not SendBack.objects.exists()


@pytest.mark.parametrize(
    "column",
    ["id", "case_id", "sent_at", "sent_by_id", "reason"],
)
def test_a_send_backs_identity_is_fixed(case, other_case, sent_back, supervisor, column):
    values = {
        "id": "id + 1000",
        "case_id": str(other_case.pk),
        "sent_at": "now() - interval '1 day'",
        "sent_by_id": str(supervisor.pk),
        "reason": "'Another reason.'",
    }

    def change():
        with connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE histology_sendback SET {column} = {values[column]} WHERE id = %s",
                [sent_back.pk],
            )

    refused("keeps its case, who sent it back, when and why", change)
    kept = SendBack.objects.get(pk=sent_back.pk)
    assert kept.case_id == case.pk and kept.reason == "Slide mislabelled."


def test_a_resolution_is_fixed_once_set(sent_back, histotechnologist, supervisor):
    resolve(sent_back, histotechnologist)
    refused(
        "stays so, with who and when",
        lambda: SendBack.objects.filter(pk=sent_back.pk).update(resolved_by=supervisor),
    )
    refused(
        "stays so, with who and when",
        lambda: SendBack.objects.filter(pk=sent_back.pk).update(
            resolved_at=timezone.now() + timedelta(days=1)
        ),
    )
    refused(
        "stays so, with who and when",
        lambda: SendBack.objects.filter(pk=sent_back.pk).update(resolved_at=None, resolved_by=None),
    )
    assert SendBack.objects.get(pk=sent_back.pk).resolved_by_id == histotechnologist.pk


def test_a_send_back_is_resolved_with_who_and_when(sent_back, histotechnologist):
    resolve(sent_back, histotechnologist)
    SendBack.objects.filter(pk=sent_back.pk).update(revision=2)
    sent_back.refresh_from_db()
    assert sent_back.resolved_at is not None and sent_back.revision == 2


@pytest.mark.parametrize("which", ["resolved_at", "resolved_by"])
def test_a_resolution_is_whole(sent_back, histotechnologist, which):
    value = timezone.now() if which == "resolved_at" else histotechnologist
    refused(
        "send_back_resolved_whole",
        lambda: SendBack.objects.filter(pk=sent_back.pk).update(**{which: value}),
        IntegrityError,
    )


def test_a_send_back_is_never_deleted(sent_back, histotechnologist):
    refused("never deleted", lambda: SendBack.objects.filter(pk=sent_back.pk).delete())
    resolve(sent_back, histotechnologist)
    refused("never deleted", lambda: SendBack.objects.all().delete())
    with connection.cursor() as cursor:
        refused("never deleted", lambda: cursor.execute("DELETE FROM histology_sendback"))
    assert SendBack.objects.count() == 1


def test_a_send_back_needs_a_reason(case, pathologist):
    refused(
        "send_back_reason_given",
        lambda: SendBack.objects.create(case=case, sent_by=pathologist, reason=""),
        IntegrityError,
    )


def test_only_one_send_back_is_open_per_case(case, other_case, sent_back, pathologist):
    refused(
        "send_back_one_open_per_case",
        lambda: SendBack.objects.create(case=case, sent_by=pathologist, reason="Again."),
        IntegrityError,
    )
    SendBack.objects.create(case=other_case, sent_by=pathologist, reason="Another case.")
    assert SendBack.objects.count() == 2


def test_a_case_sent_back_again_after_it_was_resolved_has_a_new_row(
    case, sent_back, pathologist, histotechnologist
):
    resolve(sent_back, histotechnologist)
    again = SendBack.objects.create(case=case, sent_by=pathologist, reason="Again.")
    assert again.pk != sent_back.pk and SendBack.objects.filter(case=case).count() == 2
