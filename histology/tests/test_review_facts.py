"""Independent review of feature/gross (b1d850c): what the grossing pages show and keep, the
queue's order and stages, refusals and malformed input.

Kept as regression tests of the review's findings G01 to G05. Synthetic data only.
"""

import re
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.test import Client as Browser
from django.urls import reverse
from django.utils import timezone

from cases.status import status_of
from catalog import services as catalog
from core.models import AuditEvent
from histology import views
from histology.forms import BlockForm, GrossingForm
from histology.models import Block, Grossing
from histology.services import add_blocks, correct_grossing, gross_part
from histology.tests.helpers import accession_case

pytestmark = pytest.mark.django_db


def _blocks_post(first, *notes):
    data = {
        "first_number": str(first),
        "block-TOTAL_FORMS": str(len(notes)),
        "block-INITIAL_FORMS": "0",
    }
    for index, note in enumerate(notes):
        data[f"block-{index}-content_note"] = note
    return data


def test_a_refused_addition_redraws_its_rows_under_the_numbers_they_would_take(
    client, monkeypatch, assistant, supervisor, case, parts, grossed
):
    """The page read the next number (A3) before the save; someone added A3 before the save took
    the case lock. The service refuses, naming A4. The page help says "nothing is saved and the
    page shows the new numbers" (blocks_form.html note; docs/pages/histology/blocks.json)."""
    real = views.add_blocks

    def racing(**kwargs):
        real(
            actor=supervisor,
            case_id=case.pk,
            part_id=parts[0].pk,
            first_number=3,
            blocks=["Added meanwhile"],
        )
        return real(**kwargs)

    monkeypatch.setattr(views, "add_blocks", racing)
    client.force_login(assistant)
    url = reverse("histology:blocks", args=[case.pk, parts[0].pk])
    body = client.post(url, _blocks_post(3, "Mine one", "Mine two")).content.decode()
    assert "its next block is now A4, not A3" in body
    assert Block.objects.filter(part=parts[0]).count() == 3
    shown = re.search(r'name="first_number" value="(\d+)"', body).group(1)
    labels = re.findall(r"Block (A\d+)", body)
    assert (shown, labels[:2]) == ("4", ["A4", "A5"]), (shown, labels)


def test_the_withdraw_page_marks_a_demonstration_case(
    client, assistant, accessioner, accession_args, demonstration_patient
):
    """Sibling-review rule 24 and C04 of the accession review: a demonstration case is marked
    wherever its number is shown."""
    patient = demonstration_patient
    case = accession_case(actor=accessioner, demonstration=True, **accession_args(patient=patient))
    part = case.parts.get()
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=part.pk,
        description="Demonstration description.",
        submission="entire",
        tissue_kept=False,
        blocks=["x"],
    )
    block = Block.objects.get(part=part)
    client.force_login(assistant)
    page = client.get(reverse("histology:withdraw", args=[case.pk, block.pk])).content
    assert case.number.encode() in page
    assert b"(demonstration)" in page or b"Demonstration record" in page


def test_every_narrative_field_says_not_to_repeat_the_patient_details():
    """Roadmap rule 4 and sibling-review rule 21: narrative fields are audited as written and their
    help says not to repeat a patient's name or identifiers. The description and the reasons say
    it; the inking, decalcification and block notes, audited as written too, do not."""
    helps = {
        "description": GrossingForm().fields["description"].help_text,
        "inking": GrossingForm().fields["inking"].help_text,
        "decalcification": GrossingForm().fields["decalcification"].help_text,
        "block note": BlockForm().fields["content_note"].help_text,
    }
    silent = [name for name, text in helps.items() if "patient" not in str(text)]
    assert not silent, {name: str(helps[name]) for name in silent}


def test_narrative_notes_are_audited_as_written(assistant, case, parts, grossed):
    """The inking and block notes are narrative: what is typed is in the history."""
    (made,) = add_blocks(
        actor=assistant,
        case_id=case.pk,
        part_id=parts[0].pk,
        first_number=3,
        blocks=["Note typed by the person"],
    )
    event = AuditEvent.objects.get(action="block.created", object_id=str(made.pk))
    assert event.after["content_note"] == "Note typed by the person"
    assert event.after["block"] == "A3"


def test_queue_order_and_stages_with_a_retired_priority_and_parts_grossed_out_of_order(
    client, assistant, supervisor, accessioner, accession_args, routine, stat, punch, formalin
):
    now = timezone.now()
    # Collected on the laboratory day of the earliest receipt, so no hour of the day puts the
    # collection after a receipt (rule: no test depends on the hour it runs).
    collected = timezone.localdate(now - timedelta(hours=3))
    two = [
        {"site_text": "Skin a", "procedure": punch, "fixative": formalin},
        {"site_text": "Skin b", "procedure": punch, "fixative": formalin},
    ]
    routine_old = accession_case(
        actor=accessioner,
        **accession_args(
            priority=routine,
            received_at=now - timedelta(hours=3),
            collected_on=collected,
            parts=two,
        ),
    )
    stat_new = accession_case(
        actor=accessioner,
        **accession_args(
            priority=stat, received_at=now - timedelta(hours=1), collected_on=collected
        ),
    )
    stat_old = accession_case(
        actor=accessioner,
        **accession_args(
            priority=stat, received_at=now - timedelta(hours=2), collected_on=collected
        ),
    )
    found = type(stat).objects.get(pk=stat.pk)
    catalog.update_priority(
        actor=supervisor,
        priority_id=found.pk,
        expected_revision=found.revision,
        reason="Synthetic retirement",
        is_active=False,
    )
    # Part B of the routine case grossed before part A.
    a, b = routine_old.parts.order_by("sequence")
    gross_part(
        actor=assistant,
        case_id=routine_old.pk,
        part_id=b.pk,
        description="Synthetic.",
        submission="none",
        tissue_kept=True,
    )
    assert status_of(assistant, routine_old) == "at_grossing"
    client.force_login(assistant)
    rows = list(client.get(reverse("histology:queue")).context["page_obj"])
    assert [row["case_number"] for row in rows] == [
        routine_old.number,
        stat_old.number,
        stat_new.number,
    ]
    assert (rows[0]["to_gross"], rows[0]["part_count"]) == (1, 2)
    gross_part(
        actor=assistant,
        case_id=routine_old.pk,
        part_id=a.pk,
        description="Synthetic.",
        submission="entire",
        tissue_kept=False,
        blocks=["x"],
    )
    assert status_of(assistant, routine_old) == "in_histology"
    rows = list(client.get(reverse("histology:queue")).context["page_obj"])
    assert routine_old.number not in [row["case_number"] for row in rows]


def test_a_correction_keeps_who_grossed_and_refuses_no_change_and_staleness(
    assistant, supervisor, case, parts, grossed
):
    grossing = Grossing.objects.get()
    base = {
        "actor": supervisor,
        "case_id": case.pk,
        "part_id": parts[0].pk,
        "reason": "Synthetic reason",
        "submission": grossing.submission,
        "tissue_kept": grossing.tissue_kept,
        "inking": "",
        "decalcification": "",
    }
    with pytest.raises(ValidationError, match="Nothing was changed"):
        correct_grossing(expected_revision=1, description=f"  {grossing.description}\n", **base)
    with pytest.raises(ValidationError, match="Give the reason"):
        correct_grossing(expected_revision=1, description="Changed.", **{**base, "reason": " "})
    correct_grossing(expected_revision=1, description="Changed.", **base)
    with pytest.raises(ValidationError, match="changed by someone else"):
        correct_grossing(expected_revision=1, description="Changed again.", **base)
    after = Grossing.objects.get()
    assert (after.grossed_by_id, after.grossed_at) == (assistant.pk, grossing.grossed_at)
    event = AuditEvent.objects.get(action="grossing.corrected")
    assert event.reason == "Synthetic reason"
    assert event.after["description"] == "Changed." and event.after["grossed_by"] == assistant.pk


MALFORMED = {
    "blocks": [
        {"first_number": "abc", "block-TOTAL_FORMS": "1", "block-INITIAL_FORMS": "0"},
        {"first_number": "99999999999999999999999", "block-TOTAL_FORMS": "1"},
        {"first_number": "3", "block-TOTAL_FORMS": "abc", "block-INITIAL_FORMS": "0"},
        {"first_number": "3", "block-TOTAL_FORMS": "-4", "block-INITIAL_FORMS": "0"},
        {"first_number": "3", "block-TOTAL_FORMS": "100000", "block-INITIAL_FORMS": "0"},
        {"first_number": "3"},
        {"first_number": "3", "block-TOTAL_FORMS": "abc", "add_block": "1"},
        {"first_number": "\x00", "block-TOTAL_FORMS": "1", "block-0-content_note": "\x00"},
    ],
    "gross": [
        {"description": "x", "submission": "bogus", "tissue_kept": "maybe"},
        {
            "description": "x",
            "submission": "entire",
            "tissue_kept": "no",
            "block-TOTAL_FORMS": "1",
            "block-INITIAL_FORMS": "abc",
            "block-0-content_note": "x",
        },
        {"add_block": "1", "block-TOTAL_FORMS": "999999999999999999999"},
        {
            "description": "\x00",
            "submission": "entire",
            "tissue_kept": "no",
            "block-TOTAL_FORMS": "1",
            "block-INITIAL_FORMS": "0",
            "block-0-content_note": "x",
        },
    ],
    "correct": [
        {"expected_revision": "abc", "reason": "x", "description": "x"},
        {
            "expected_revision": "99999999999999999999999",
            "reason": "x",
            "description": "x",
            "submission": "entire",
            "tissue_kept": "no",
        },
        {"expected_revision": "0", "reason": "x"},
    ],
    "withdraw": [
        {"expected_revision": "abc", "reason": "x"},
        {"expected_revision": "99999999999999999999999", "reason": "x"},
    ],
}


def test_malformed_input_is_never_a_server_error(assistant, case, parts, grossed):
    browser = Browser(raise_request_exception=False)
    browser.force_login(assistant)
    block = Block.objects.order_by("number").first()
    urls = {
        "blocks": reverse("histology:blocks", args=[case.pk, parts[0].pk]),
        "gross": reverse("histology:gross", args=[case.pk, parts[1].pk]),
        "correct": reverse("histology:correct", args=[case.pk, parts[0].pk]),
        "withdraw": reverse("histology:withdraw", args=[case.pk, block.pk]),
    }
    failures = []
    for name, posts in MALFORMED.items():
        for data in posts:
            response = browser.post(urls[name], data)
            if response.status_code >= 500:
                failures.append((name, data, response.status_code))
    huge = "9" * 25
    for url in (
        f"/histology/cases/{huge}/",
        f"/histology/cases/{case.pk}/parts/{huge}/gross/",
        f"/histology/cases/{huge}/parts/{parts[0].pk}/blocks/",
        f"/histology/cases/{case.pk}/blocks/{huge}/withdraw/",
    ):
        response = browser.get(url)
        if response.status_code >= 500:
            failures.append((url, response.status_code))
    assert not failures, failures
    assert Block.objects.count() == 2 and Grossing.objects.get().revision == 1


def test_a_second_seed_run_reports_no_refusal_of_grossing_it_already_made(monkeypatch):
    """Sibling-review rule 23: the seed reports how many records the laboratory's configuration or
    edits refused. A rerun finds the demonstration grossing already made and reports it as
    refused by the setup (histology/seed.py); the cases seed says nothing on a rerun."""
    from io import StringIO

    from django.core.management import call_command

    from cases.models import Case
    from cases.status import with_status
    from histology.models import Slide, SlideKind
    from histology.seed import DEMO_GROSSING
    from tests.test_demo_seed import SHARED

    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    # One part of each DEMO_GROSSING case listed, and the case ready for review (DEMO-REQ-003).
    # (DEMO-REQ-016 is taken to Ready for review by staining and checking, not by grossing.)
    expected_grossing = sum(len(parts) for parts in DEMO_GROSSING.values()) + 1
    first = StringIO()
    call_command("seed_demo", stdout=first)
    assert Grossing.objects.count() == expected_grossing and "Skipped" not in first.getvalue()
    cases = Case.objects.filter(is_demonstration=True)
    assert cases.count() == 26
    assert set(cases.values_list("client__account_number", flat=True)) == {
        "EXDERM",
        "EXGI",
        "EXWHC",
        "EXCH",
        "EXREF",
    }
    assert set(cases.values_list("case_type__code", flat=True)) == {
        "SURG",
        "DERM",
        "GYN",
        "NONGYN",
        "CONSULT",
        "CLIN",
    }
    assert set(cases.values_list("priority__code", flat=True)) == {
        "STAT",
        "RUSH",
        "ASAP",
        "ROUTINE",
    }
    annotated = with_status(cases)
    gynecologic = {f"DEMO-REQ-{index:03d}": "in_histology" for index in range(21, 25)}
    screening_examples = annotated.filter(submitter_reference__in=gynecologic)
    assert dict(screening_examples.values_list("submitter_reference", "status")) == gynecologic
    assert set(annotated.values_list("status", flat=True)) == {
        "accessioned",
        "at_grossing",
        "in_histology",
        "ready_for_review",
        # DEMO-REQ-017, whose further work leaves one order to fulfill.
        "further_work",
        # DEMO-REQ-008, which the cases seed cancels (cases.seed).
        "cancelled",
    }
    # DEMO-REQ-003, and DEMO-REQ-016, which the seed stains and checks and leaves unassigned (the
    # dashboards' Unassigned cases ready for review). DEMO-REQ-CLIN-02 is a clinical case with every
    # result reviewed (clinical.seed).
    assert {case.submitter_reference for case in annotated.filter(status="ready_for_review")} == {
        "DEMO-REQ-003",
        "DEMO-REQ-016",
        "DEMO-REQ-CLIN-02",
    }
    assert {case.submitter_reference for case in annotated.filter(status="further_work")} == {
        "DEMO-REQ-017"
    }
    # Both queues stay under a single page (25 rows) so journeys find rows on page 1.
    assert annotated.filter(status__in=["accessioned", "at_grossing"]).count() < 25
    assert Block.objects.filter(withdrawn_at__isnull=True, slides__isnull=True).count() < 25
    assert set(Slide.objects.values_list("kind", flat=True)) == {
        SlideKind.INITIAL,
        SlideKind.LEVEL,
        SlideKind.DEEPER,
        SlideKind.RECUT,
        SlideKind.UNSTAINED,
        SlideKind.TOUCH,
        SlideKind.SMEAR,
        SlideKind.LIQUID_BASED,
        SlideKind.RECEIVED,
    }
    first_slides = Slide.objects.count()
    assert first_slides >= 30
    second = StringIO()
    call_command("seed_demo", stdout=second)
    assert Grossing.objects.count() == expected_grossing
    assert Slide.objects.count() == first_slides
    assert "refused" not in second.getvalue(), second.getvalue()
    assert "Skipped" not in second.getvalue(), second.getvalue()
