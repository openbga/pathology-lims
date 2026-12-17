"""The bench shows the remaining work without opening protected screening details."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from cases.status import status_of
from core.models import AccessKind, AccessRecord, AuditEvent
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from cytology.tests.screen_helpers import block, details, direct, screen
from histology import staining_views
from histology.checking import handoffs, histology_work, mark_ready_again, send_back
from histology.models import SendBack
from histology.selectors import staining_queue
from histology.status import IN_HISTOLOGY, READY_FOR_REVIEW
from histology.tests.test_cytology_readiness import screened as screened
from histology.tests.test_staining_review import commit_elsewhere, hidden
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, main_text
from histology.tests.test_staining_services import cut, done, reject

pytestmark = pytest.mark.django_db


def test_ungrossed_case_links_the_bench_and_names_missing_work_without_narrative(
    client, cyto_case, cyto_parts, histotechnologist, screener, he, billing, make_user, clinic
):
    case = cyto_case
    slide_page = url("slides", case.pk)
    bench = url("staining-case", case.pk)
    client.force_login(histotechnologist)
    body = client.get(reverse("cases:detail", args=[case.pk])).content.decode()
    assert slide_page in body and bench in body
    slides = main_text(client.get(slide_page))
    assert "No blocks awaiting first slides" in slides and "No blocks or slides recorded" in slides
    assert "Parts A, B need a direct preparation or cell block" in main_text(client.get(bench))

    details(screener, cyto_parts[0], "Internal part observation.")
    done(histotechnologist, case, direct(screener, cyto_parts[0], he))
    screen(screener, case, notes="Internal screening text.")
    page = client.get(bench)
    assert "Part B needs a direct preparation or cell block" in main_text(page)
    assert "Screening pending" not in main_text(page)
    assert not page.context["complete"]
    cell = block(screener, cyto_parts[1])
    cut(histotechnologist, case, cell, kind="unstained")

    for user in (billing, histotechnologist, screener):
        client.force_login(user)
        page = client.get(bench)
        shown = main_text(page)
        assert "Cell block B1 needs a slide for review" in shown
        assert "Screening pending" in shown and "To prepare" not in shown
        assert ("Open Cytology" in shown) == (user == screener)
        assert not page.context["complete"] and "no-store" in page["Cache-Control"]
        for private in (
            "Internal part observation.",
            "Internal screening text.",
            case.patient.number,
        ):
            assert private not in page.content.decode()
    assert (
        AccessRecord.objects.filter(
            account=billing,
            kind=AccessKind.RECORD,
            object_type="cases.case",
            object_id=str(case.pk),
            patient_at_read_id=case.patient_id,
        ).count()
        == 1
    )
    client.force_login(make_user("portal-reader", client=clinic))
    for address in (slide_page, bench):
        denied = client.get(address)
        assert denied.status_code == 403 and case.number not in denied.content.decode()


def test_resolve_physical_work_first_then_wait_for_current_screening(
    client, screened, cyto_case, cyto_parts, screener, histotechnologist, pathologist
):
    case = cyto_case
    bench = url("staining-case", case.pk)
    sent = send_back(
        actor=pathologist,
        case_id=case.pk,
        reason="Review the preparation.",
        seen_handoffs=0,
        seen_work=histology_work(case.pk),
    )
    assert status_of(screener, case) == IN_HISTOLOGY
    target = dict(case_id=case.pk, send_back_id=sent.pk)
    with pytest.raises(PermissionDenied):
        mark_ready_again(actor=screener, **target)
    client.force_login(screener)
    assert not button(client.get(bench), "Mark ready again")
    assert client.post(url("ready-again", case.pk), {"send_back": sent.pk}).status_code == 403

    client.force_login(histotechnologist)
    assert button(client.get(bench), "Mark ready again")
    reject(histotechnologist, case, screened[0], to_cut_again=False)
    cell = block(screener, cyto_parts[0])
    cut(histotechnologist, case, cell, kind="unstained")
    refused = client.get(bench)
    assert not button(refused, "Mark ready again")
    assert "Cell block A1 needs a slide for review" in main_text(refused)
    with pytest.raises(ValidationError, match="not complete"):
        mark_ready_again(actor=histotechnologist, **target)
    assert handoffs(case.pk) == 1
    done(histotechnologist, case, *cut(histotechnologist, case, cell))
    current = client.get(bench)
    assert button(current, "Mark ready again")
    assert "The case still needs screening" in main_text(current)
    resolved = client.post(url("ready-again", case.pk), {"send_back": sent.pk}, follow=True)
    assert "The send-back was resolved." in resolved.content.decode()
    assert not button(resolved, "Mark ready again")
    assert "Screening pending" in main_text(resolved)
    assert handoffs(case.pk) == 2 and not staining_queue(histotechnologist).exists()
    assert AuditEvent.objects.get(action="case.ready_again").actor_id == histotechnologist.pk
    assert status_of(pathologist, case) == IN_HISTOLOGY
    screen(screener, case, "A1")
    assert status_of(pathologist, case) == READY_FOR_REVIEW
    assert "Every active preparation has a current screening" in main_text(client.get(bench))


@pytest.mark.parametrize("change", ["screening", "part"])
def test_send_back_page_detects_intervening_corrections_even_after_ready_returns(
    client, screened, cyto_case, cyto_parts, pathologist, screener, change
):
    case = cyto_case
    client.force_login(pathologist)
    address = url("send-back", case.pk)
    post = hidden(client.get(address).context["form"]) | {"reason": "Check the labels."}
    if change == "screening":
        for notes in ("Internal change.", ""):
            screen(screener, case, action="correct", notes=notes, reason="Update.")
    else:
        details(screener, cyto_parts[0], "Internal change.", reason="Update.")
        assert status_of(pathologist, case) == IN_HISTOLOGY
        screen(screener, case, reason="Reviewed corrected details.")
    assert status_of(pathologist, case) == READY_FOR_REVIEW
    page = client.post(address, post)
    assert page.status_code == 200 and "changed after this page was drawn" in main_text(page)
    assert "Internal change." not in page.content.decode()
    assert (
        not SendBack.objects.exists()
        and not AuditEvent.objects.filter(action="case.sent_back").exists()
    )
    assert int(hidden(page.context["form"])["seen_work"]) == int(post["seen_work"]) + 2


@pytest.mark.django_db(transaction=True)
def test_bench_progress_and_status_use_one_reading_across_a_void(
    client, screened, cyto_case, pathologist, screener, monkeypatch
):
    client.force_login(pathologist)
    address = url("staining-case", cyto_case.pk)
    original = staining_views.case_facts

    def interleave(*args, **kwargs):
        facts = original(*args, **kwargs)
        commit_elsewhere(lambda: screen(screener, cyto_case, action="void", reason="In error."))
        return facts

    with monkeypatch.context() as change:
        change.setattr(staining_views, "case_facts", interleave)
        page = client.get(address)
    assert page.context["case"].status == READY_FOR_REVIEW and page.context["can_send_back"]
    assert not page.context["screening_pending"]
    fresh = client.get(address)
    assert fresh.context["case"].status == IN_HISTOLOGY and not fresh.context["can_send_back"]
    assert fresh.context["complete"] and fresh.context["screening_pending"]
