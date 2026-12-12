"""A closed case takes no work (review round 1 of sign-out, SO04): every histology entry point, the
assignment and the draft services refuse a signed-out case through the one case lock
(cases.services.lock_case_parts), and the histology pages refuse it too, a form opened before the
case closed included. Synthetic data only."""

import io

import pytest
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.urls import reverse
from PIL import Image

from attachments.inspection import inspect_bytes
from cases import status
from cases.closing import CLOSED_PAGE, CLOSED_POST
from cases.services import lock_case_parts
from core.models import AuditEvent
from histology.checking import (
    handoffs,
    histology_work,
    mark_ready_again,
    record_checked,
    record_stained,
    reject_slide,
    send_back,
)
from histology.microtomy import Cut, cut_again, cut_slides, prepare_from_part
from histology.models import Block, Grossing, Slide
from histology.services import (
    add_blocks,
    add_photographs,
    correct_grossing,
    gross_part,
    withdraw_block,
)
from reports.tests.conftest import *  # noqa: F403 - the sign-out fixtures, the slide case among them
from reports.tests.conftest import sign
from signout import diagnosis
from signout import services as assignments
from signout.models import Assignment, Diagnosis

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]


def png():
    out = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(out, format="PNG")
    return out.getvalue()


@pytest.fixture
def signed_case(slide_case, signer):
    """`slide_case` signed out: (case, its slide, its block)."""
    case, slide = slide_case
    sign(signer, case)
    assert status.status_of(signer, case) == "signed_out"
    return case, slide, Block.objects.get(pk=slide.block_id)


def work_of(case):
    """Everything histology, assignment and drafts hold of the case."""
    return (
        list(Block.objects.filter(part__case=case).order_by("pk").values()),
        list(Slide.objects.filter(part__case=case).order_by("pk").values()),
        list(Grossing.objects.filter(part__case=case).order_by("pk").values()),
        list(Assignment.objects.filter(case=case).order_by("pk").values()),
        list(Diagnosis.objects.filter(case=case).order_by("pk").values()),
        AuditEvent.objects.count(),
    )


def entry_points(case, slide, block, people):
    part = case.parts.get()
    draft = Diagnosis.objects.filter(case=case).first()
    return {
        "gross": lambda: gross_part(
            actor=people["assistant"],
            case_id=case.pk,
            part_id=part.pk,
            description="Synthetic again.",
            submission="entire",
            tissue_kept=False,
            blocks=["Again"],
        ),
        "blocks": lambda: add_blocks(
            actor=people["assistant"],
            case_id=case.pk,
            part_id=part.pk,
            first_number=2,
            blocks=["Synthetic additional block"],
        ),
        "correct": lambda: correct_grossing(
            actor=people["assistant"],
            case_id=case.pk,
            part_id=part.pk,
            expected_revision=Grossing.objects.get(part=part).revision,
            reason="Synthetic correction.",
            description="Corrected after sign-out.",
            submission="entire",
            tissue_kept=False,
            inking="",
            decalcification="",
        ),
        "withdraw": lambda: withdraw_block(
            actor=people["assistant"],
            case_id=case.pk,
            block_id=block.pk,
            expected_revision=block.revision,
            reason="Synthetic withdrawal.",
        ),
        "photographs": lambda: add_photographs(
            actor=people["assistant"],
            case_id=case.pk,
            part_id=part.pk,
            files=[inspect_bytes("example.png", png())],
        ),
        "cut": lambda: cut_slides(
            actor=people["histotechnologist"],
            case_id=case.pk,
            cuts=[Cut(block.pk, 2, 1)],
            kind="level",
            stain=people["he"].pk,
        ),
        "cut_case": lambda: cut_slides(
            actor=people["histotechnologist"],
            case_id=case.pk,
            cuts=[Cut(block.pk, 2, 1)],
            kind="initial",
            stain=people["he"].pk,
        ),
        "prepare": lambda: prepare_from_part(
            actor=people["histotechnologist"],
            case_id=case.pk,
            part_id=part.pk,
            first=1,
            count=1,
            kind="touch",
            stain=people["he"].pk,
        ),
        "cut_again": lambda: cut_again(
            actor=people["histotechnologist"],
            case_id=case.pk,
            slide_id=slide.pk,
            first=2,
            stain=people["he"].pk,
        ),
        "stained": lambda: record_stained(
            actor=people["histotechnologist"], case_id=case.pk, slides=[slide.pk]
        ),
        "checked": lambda: record_checked(
            actor=people["histotechnologist"], case_id=case.pk, slides=[slide.pk]
        ),
        "reject": lambda: reject_slide(
            actor=people["histotechnologist"],
            case_id=case.pk,
            slide_id=slide.pk,
            expected_revision=slide.revision,
            reason="Synthetic quality check.",
            to_cut_again=True,
        ),
        "send_back": lambda: send_back(
            actor=people["signer"],
            case_id=case.pk,
            reason="Synthetic request.",
            seen_handoffs=handoffs(case.pk),
            seen_work=histology_work(case.pk),
        ),
        "ready_again": lambda: mark_ready_again(
            actor=people["histotechnologist"], case_id=case.pk, send_back_id=1
        ),
        "assign": lambda: assignments.assign_case(
            actor=people["supervisor"],
            case_id=case.pk,
            pathologist=people["pathologist"].pk,
            seen=Assignment.objects.get(case=case).pk,
            reason="Synthetic coverage.",
        ),
        "take": lambda: assignments.take_case(
            actor=people["pathologist"],
            case_id=case.pk,
            seen=Assignment.objects.get(case=case).pk,
            reason="Synthetic coverage.",
        ),
        "draft": lambda: diagnosis.save_diagnosis(
            actor=people["signer"], case_id=case.pk, parts=[part.pk], text="Late draft."
        ),
        "change_draft": lambda: diagnosis.save_diagnosis(
            actor=people["signer"],
            case_id=case.pk,
            parts=[part.pk],
            text="Changed late.",
            diagnosis_id=draft.pk,
            expected_revision=draft.revision,
        ),
        "remove_draft": lambda: diagnosis.remove_diagnosis(
            actor=people["signer"],
            case_id=case.pk,
            diagnosis_id=draft.pk,
            expected_revision=draft.revision,
        ),
    }


HISTOLOGY = [
    "gross",
    "blocks",
    "correct",
    "withdraw",
    "photographs",
    "cut",
    "cut_case",
    "prepare",
    "cut_again",
    "stained",
    "checked",
    "reject",
    "send_back",
    "ready_again",
]
SIGN_OUT_SIDE = {
    "assign": assignments.NOT_OPEN,
    "take": assignments.NOT_OPEN,
    "draft": diagnosis.NOT_OPEN,
    "change_draft": diagnosis.NOT_OPEN,
    "remove_draft": diagnosis.NOT_OPEN,
}


@pytest.fixture
def people(assistant, histotechnologist, supervisor, signer, pathologist, he):
    return {
        "assistant": assistant,
        "histotechnologist": histotechnologist,
        "supervisor": supervisor,
        "signer": signer,
        "pathologist": pathologist,
        "he": he,
    }


@pytest.mark.parametrize("entry", HISTOLOGY)
def test_every_histology_entry_point_refuses_a_closed_case(signed_case, people, entry):
    case, slide, block = signed_case
    before = work_of(case)
    with pytest.raises(ValidationError) as refused:
        entry_points(case, slide, block, people)[entry]()
    assert refused.value.code == "closed"
    assert refused.value.messages == [
        "This case is closed: it is Signed out, so it takes no more work. Nothing was saved."
    ]
    assert work_of(case) == before


@pytest.mark.parametrize("entry", sorted(SIGN_OUT_SIDE))
def test_the_assignment_and_draft_services_refuse_a_closed_case(signed_case, people, entry):
    case, slide, block = signed_case
    before = work_of(case)
    with pytest.raises(ValidationError) as refused:
        entry_points(case, slide, block, people)[entry]()
    assert refused.value.messages == [SIGN_OUT_SIDE[entry]]
    assert work_of(case) == before


def test_a_cancelled_case_is_refused_in_the_same_words(slide_case, signer, accessioner):
    """Cancelled (case corrections, #19), the other closed stage, is refused by the same refusal:
    the case is cancelled for real, nothing registered for the test."""
    from django.db import transaction

    from cases.tests.issued import cancel_case

    case, _slide = slide_case
    cancel_case(actor=accessioner, case_id=case.pk, reason="Synthetic request withdrawn.")
    with pytest.raises(ValidationError) as refused, transaction.atomic():
        lock_case_parts(actor=signer, case_id=case.pk)
    assert refused.value.code == "closed" and refused.value.params == {"stage": "cancelled"}
    assert refused.value.messages[0].startswith("This case is closed: it is Cancelled,")
    with transaction.atomic():
        locked, _parts = lock_case_parts(actor=signer, case_id=case.pk, open_only=False)
    assert locked.status == "cancelled"


def test_the_flag_is_a_real_boolean(slide_case, signer):
    from django.db import transaction

    case, _slide = slide_case
    with pytest.raises(TypeError), transaction.atomic():
        lock_case_parts(actor=signer, case_id=case.pk, open_only="no")


# --- The pages ---------------------------------------------------------------------------------


def said(response):
    return [str(message) for message in get_messages(response.wsgi_request)]


def action_pages(case, slide, block):
    part = case.parts.get()
    return {
        "gross": reverse("histology:gross", args=[case.pk, part.pk]),
        "blocks": reverse("histology:blocks", args=[case.pk, part.pk]),
        "correct": reverse("histology:correct", args=[case.pk, part.pk]),
        "photographs": reverse("histology:photographs", args=[case.pk, part.pk]),
        "withdraw": reverse("histology:withdraw", args=[case.pk, block.pk]),
        "cut": reverse("histology:cut", args=[case.pk, block.pk]),
        "cut_case": reverse("histology:cut-case", args=[case.pk]),
        "prepare": reverse("histology:prepare", args=[case.pk, part.pk]),
        "cut_again": reverse("histology:cut-again", args=[case.pk, slide.pk]),
        "reject": reverse("histology:reject", args=[case.pk, slide.pk]),
        "send_back": reverse("histology:send-back", args=[case.pk]),
    }


POST_ONLY = {
    "stained": "histology:stained",
    "checked": "histology:checked",
    "scan": "histology:scan",
    "ready_again": "histology:ready-again",
}


def test_every_histology_page_refuses_a_closed_case(client, signed_case, supervisor):
    case, slide, block = signed_case
    client.force_login(supervisor)
    detail = reverse("cases:detail", args=[case.pk])
    expected = f"{CLOSED_PAGE.format(status='Signed out')} Case {case.number}."
    for name, url in action_pages(case, slide, block).items():
        response = client.get(url)
        assert (response.status_code, response.url) == (302, detail), name
        assert said(response)[-1] == expected, name
    posted = f"{CLOSED_POST.format(status='Signed out')} Case {case.number}."
    for name, route in POST_ONLY.items():
        response = client.post(reverse(route, args=[case.pk]), {})
        assert (response.status_code, response.url) == (302, detail), name
        assert said(response)[-1] == posted, name


def test_a_form_opened_before_sign_out_is_refused_as_out_of_date(
    client, slide_case, signer, histotechnologist
):
    case, slide = slide_case
    client.force_login(histotechnologist)
    url = reverse("histology:reject", args=[case.pk, slide.pk])
    form = client.get(url).context["form"]
    sign(signer, case)
    before = work_of(case)
    response = client.post(
        url,
        {
            "expected_revision": form["expected_revision"].value(),
            "seen_controls": form["seen_controls"].value(),
            "reason": "A fold was found during the example check.",
            "to_cut_again": "yes",
        },
    )
    assert response.status_code == 302
    assert said(response) == [f"{CLOSED_POST.format(status='Signed out')} Case {case.number}."]
    assert work_of(case) == before


def test_a_case_closed_while_the_post_was_saved_is_said_closed(
    client, slide_case, signer, histotechnologist, monkeypatch
):
    """The page's first reading saw the case open; the sign-out committed before the service took
    the case lock: the service refuses, and the page says the case is closed."""
    from histology import staining_views

    case, slide = slide_case
    client.force_login(histotechnologist)
    url = reverse("histology:reject", args=[case.pk, slide.pk])
    form = client.get(url).context["form"]
    real = staining_views.reject_slide

    def signed_meanwhile(**kwargs):
        sign(signer, case)
        return real(**kwargs)

    monkeypatch.setattr(staining_views, "reject_slide", signed_meanwhile)
    response = client.post(
        url,
        {
            "expected_revision": form["expected_revision"].value(),
            "seen_controls": form["seen_controls"].value(),
            "reason": "Synthetic.",
            "to_cut_again": "yes",
        },
    )
    assert response.status_code == 302
    assert said(response) == [f"{CLOSED_POST.format(status='Signed out')} Case {case.number}."]
    assert not Slide.objects.get(pk=slide.pk).to_cut_again


@pytest.mark.parametrize(
    ("route", "offered"),
    [
        ("histology:case", ["Add blocks", "Correct gross description", "Withdraw block"]),
        ("histology:slides", ["Cut slides from block", "Make preparations", "Cut first slides"]),
        ("histology:staining-case", ["Reject slide", "Record stained", "Record checked"]),
    ],
)
def test_the_overview_pages_show_a_closed_case_without_offering_work(
    client, signed_case, supervisor, route, offered
):
    from signout.tests.test_review_diagnosis_round1_interface import content, main

    case, _slide, _block = signed_case
    client.force_login(supervisor)
    text = " ".join(content(main(client.get(reverse(route, args=[case.pk])))).split())
    assert "This case is closed: it is Signed out, so it takes no more work." in text
    for label in offered:
        assert label not in text, label


@pytest.mark.parametrize(
    ("route", "offered"),
    [
        ("histology:case", ["Add blocks", "Correct gross description", "Withdraw block"]),
        ("histology:slides", ["Cut slides from block", "Make preparations"]),
        ("histology:staining-case", ["Reject slide"]),
    ],
)
def test_the_same_pages_offer_that_work_while_the_case_is_open(
    client, slide_case, supervisor, route, offered
):
    from signout.tests.test_review_diagnosis_round1_interface import content, main

    case, _slide = slide_case
    client.force_login(supervisor)
    text = " ".join(content(main(client.get(reverse(route, args=[case.pk])))).split())
    assert "This case is closed" not in text
    for label in offered:
        assert label in text, label
