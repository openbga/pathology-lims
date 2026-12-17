"""Shared stage, queue and handoff decisions for synthetic non-gynecologic cases."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.selectors import case_facts, list_rows, readable_cases
from cases.status import ACCESSIONED, CANCELLED, status_of, with_status
from cases.tests.issued import cancel_case, correct_part
from core.models import AuditEvent, Lab
from cytology import coverage
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from cytology.tests.screen_helpers import block, details, direct, screen
from histology.checking import histology_work, send_back
from histology.microtomy import prepare_from_part
from histology.models import Grossing, SendBack
from histology.queues import in_fixative_since_before
from histology.selectors import grossing_queue, microtomy_queue, staining_queue
from histology.status import IN_HISTOLOGY, READY_FOR_REVIEW, ready_for_review, slides_complete
from histology.tests.helpers import accession_case
from histology.tests.test_cytology import withdraw
from histology.tests.test_dashboard import dashboard, figures, listed, placed_in_fixative
from histology.tests.test_staining_services import check, cut, done, gross, recut, reject, stain
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.selectors import HISTOLOGY, READY, unassigned_cases, worklist_cases
from signout.services import take_case

pytestmark = pytest.mark.django_db


def assert_progress(user, case, stage, *, complete=False, pending=False):
    """The shared filters and the case's displayed status must all agree."""
    current = with_status(readable_cases(user).filter(pk=case.pk))
    row = current.values(
        "status",
        physical=slides_complete(),
        waiting=coverage.pending_screening(),
        ready=ready_for_review(),
    ).get()
    assert row == dict(
        status=stage, physical=complete, waiting=pending, ready=stage == READY_FOR_REVIEW
    )
    facts = case_facts(user, case.pk)
    assert facts.cytology_workflow and facts.status == stage
    assert list_rows(user).filter(case_pk=case.pk, status=stage).count() == 1


@pytest.fixture
def screened(cyto_case, cyto_parts, screener, histotechnologist, he):
    slides = []
    for part in cyto_parts:
        details(screener, part)
        slides.append(direct(screener, part, he))
    done(histotechnologist, cyto_case, *slides)
    for code in ("A-1", "B-1"):
        screen(screener, cyto_case, code)
    assert status_of(screener, cyto_case) == READY_FOR_REVIEW
    return slides


def test_grossing_is_optional_and_never_substitutes_for_a_preparation(
    cyto_case, cyto_parts, assistant, histotechnologist, screener, he
):
    a, b = cyto_parts
    for part in (a, b):
        gross(assistant, cyto_case, part, [], submission="none")
        assert_progress(assistant, cyto_case, ACCESSIONED)
    first = direct(screener, a, he)
    assert_progress(assistant, cyto_case, IN_HISTOLOGY, pending=True)
    done(histotechnologist, cyto_case, first)
    details(screener, a)
    screen(screener, cyto_case)
    assert_progress(assistant, cyto_case, IN_HISTOLOGY)
    # A smear made by an ordinary cutter counts just like the screener's slide.
    (second,) = prepare_from_part(
        actor=histotechnologist,
        case_id=cyto_case.pk,
        part_id=b.pk,
        first=1,
        count=1,
        kind="smear",
        stain=he,
    )
    done(histotechnologist, cyto_case, second)
    assert_progress(assistant, cyto_case, IN_HISTOLOGY, complete=True, pending=True)
    details(screener, b)
    screen(screener, cyto_case, "B-1")
    assert_progress(assistant, cyto_case, READY_FOR_REVIEW, complete=True)


def test_direct_and_cell_block_work_need_current_coverage_on_every_remaining_part(
    cyto_case, cyto_parts, screener, histotechnologist, he, assistant
):
    case, bench = cyto_case, histotechnologist
    a, b = cyto_parts
    first = block(screener, a)
    assert_progress(bench, case, IN_HISTOLOGY, pending=True)
    assert microtomy_queue(bench).get()["block_pk"] == first.pk
    withdraw(assistant, a, first)
    assert_progress(bench, case, ACCESSIONED)
    assert not microtomy_queue(bench).exists()

    cell = block(screener, a)
    slide = direct(screener, b, he, "liquid_based")
    assert staining_queue(bench).get()["to_stain"] == 1
    stain(bench, case, slide)
    assert staining_queue(bench).get()["to_check"] == 1
    check(bench, case, slide)
    for part in (a, b):
        details(screener, part)
    screen(screener, case, "B-1")
    assert_progress(bench, case, IN_HISTOLOGY, pending=True)
    (aside,) = cut(bench, case, cell, kind="unstained")
    assert not microtomy_queue(bench).exists() and not staining_queue(bench).exists()
    assert_progress(bench, case, IN_HISTOLOGY, pending=True)
    (checked,) = cut(bench, case, cell)
    done(bench, case, checked)
    assert_progress(bench, case, IN_HISTOLOGY, complete=True, pending=True)
    screen(screener, case, "A2")
    assert_progress(bench, case, READY_FOR_REVIEW, complete=True)
    assert not Grossing.objects.exists()

    # A replacement is owed even when it will itself be set aside.
    reject(bench, case, aside)
    assert_progress(bench, case, IN_HISTOLOGY, pending=True)
    assert microtomy_queue(bench).get()["cut_again"]
    recut(bench, case, aside, stain=None)
    assert_progress(bench, case, READY_FOR_REVIEW, complete=True)
    (added,) = cut(bench, case, cell)
    assert_progress(bench, case, IN_HISTOLOGY, pending=True)
    done(bench, case, added)
    assert_progress(bench, case, IN_HISTOLOGY, complete=True, pending=True)
    screen(screener, case, "A2", reason="Additional slide.")
    reject(bench, case, checked, to_cut_again=False)
    assert_progress(bench, case, IN_HISTOLOGY, complete=True, pending=True)
    reject(bench, case, added, to_cut_again=False)
    assert_progress(bench, case, IN_HISTOLOGY, pending=True)


def test_replacement_and_source_corrections_need_fresh_screening(
    screened, cyto_case, cyto_parts, screener, histotechnologist, accessioner
):
    case = cyto_case
    reject(histotechnologist, case, screened[0])
    assert staining_queue(screener).get()["to_cut_again"] == 1
    assert_progress(screener, case, IN_HISTOLOGY)
    replacement = recut(histotechnologist, case, screened[0], first=2)
    assert_progress(screener, case, IN_HISTOLOGY, pending=True)
    done(histotechnologist, case, replacement)
    assert_progress(screener, case, IN_HISTOLOGY, complete=True, pending=True)
    screen(screener, case, "A-2")
    assert_progress(screener, case, READY_FOR_REVIEW, complete=True)
    for site in ("Updated source", cyto_parts[0].site_text):
        correct_part(
            actor=accessioner,
            case_id=case.pk,
            part_id=cyto_parts[0].pk,
            site_text=site,
            reason="Review the recorded source.",
        )
        assert_progress(screener, case, IN_HISTOLOGY, complete=True, pending=True)
    screen(screener, case, "A-2", reason="Reviewed the current source.")
    assert_progress(screener, case, READY_FOR_REVIEW, complete=True)


def test_holds_are_separate_and_rejected_parts_drop_out_of_work(
    screened, cyto_case, cyto_parts, screener, histotechnologist, accessioner, reason, he
):
    case = cyto_case
    block(screener, cyto_parts[0])
    direct(screener, cyto_parts[0], he)
    assert_progress(screener, case, IN_HISTOLOGY, pending=True)
    issue = raised(accessioner, case, reason, cyto_parts[0])
    decided(accessioner, issue, "reject", reviewed_material=True)
    assert not microtomy_queue(histotechnologist).exists()
    assert not staining_queue(histotechnologist).exists()
    assert_progress(screener, case, READY_FOR_REVIEW, complete=True)
    raised(accessioner, case, reason, cyto_parts[1])
    assert_progress(screener, case, READY_FOR_REVIEW, complete=True)
    cancel_case(actor=accessioner, case_id=case.pk, reason="Duplicate accession.")
    assert status_of(screener, case) == CANCELLED
    assert case_facts(screener, case.pk) is None
    assert case_facts(screener, case.pk, records=True).cytology_workflow
    assert not unassigned_cases(screener).filter(pk=case.pk).exists()


def test_every_part_and_screening_append_counts_once_and_rollbacks_do_not(
    cyto_case, cyto_parts, screener, histotechnologist, he
):
    case, a = cyto_case, cyto_parts[0]
    done(histotechnologist, case, direct(screener, a, he))
    start = histology_work(case.pk)
    details(screener, a)
    assert histology_work(case.pk) == start + 1
    screen(screener, case)
    assert histology_work(case.pk) == start + 2
    screen(screener, case, action="correct", notes="Reviewed again.", reason="Clarification.")
    assert histology_work(case.pk) == start + 3
    screen(screener, case, action="void", reason="Recorded in error.")
    assert histology_work(case.pk) == start + 4
    screen(screener, case, reason="New examination.")
    with transaction.atomic():
        details(screener, a, "Updated.", reason="Updated part.")
        assert histology_work(case.pk, lock=True) == start + 6
        transaction.set_rollback(True)
    assert histology_work(case.pk) == start + 5
    details(screener, a, "Updated.", reason="Updated part.")
    assert histology_work(case.pk) == start + 6


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("commit", [True, False])
def test_send_back_checks_current_screening_after_waiting_for_the_case(
    screened, cyto_case, screener, pathologist, commit
):
    reviewed = partial(
        send_back,
        actor=pathologist,
        case_id=cyto_case.pk,
        seen_handoffs=0,
        seen_work=histology_work(cyto_case.pk),
        reason="Review the slide labels.",
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            screen(screener, cyto_case, action="correct", notes="New note.", reason="Correction.")
            pid, request = submit(pool, reviewed)
            wait_for_block(pid, backend_pid(), request)
            if not commit:
                transaction.set_rollback(True)
        if commit:
            with pytest.raises(ValidationError, match="changed after"):
                request.result(timeout=WAIT)
            assert not SendBack.objects.exists()
            assert not AuditEvent.objects.filter(action="case.sent_back").exists()
            assert status_of(pathologist, cyto_case) == READY_FOR_REVIEW
        else:
            assert request.result(timeout=WAIT).sent_by_id == pathologist.pk
            assert status_of(pathologist, cyto_case) == IN_HISTOLOGY


def test_grossing_and_fixative_filters_include_only_routine_grossing(
    client, assistant, accessioner, case, cyto_case, cyto_parts
):
    Lab.objects.create(pk=1, name="Synthetic laboratory", fixative_limit_hours=1)
    now = timezone.now()
    placed_in_fixative(accessioner, cyto_parts, now - timedelta(hours=8))
    placed_in_fixative(accessioner, case.parts.all(), now - timedelta(hours=2))
    assert grossing_queue(assistant).get()["case_pk"] == case.pk
    assert readable_cases(assistant).filter(in_fixative_since_before(now)).get() == case.pk
    shown = figures(dashboard(client, assistant))
    for key in ("cases_to_gross", "fixative_too_long"):
        row = shown[key]
        assert row["count"] == listed(client, row["url"]) == 1
    assert shown["fixative_too_long"]["oldest_at"] == now - timedelta(hours=2)
    assert listed(client, reverse("histology:queue", query={"q": cyto_case.number})) == 0


def test_case_filters_dashboard_and_worklist_follow_each_transition(
    client, cyto_case, cyto_parts, screener, supervisor, pathologist, histotechnologist, he
):
    case = cyto_case
    take_case(actor=pathologist, case_id=case.pk, seen=None)

    def verify(stage):
        ready = stage == READY_FOR_REVIEW
        assert worklist_cases(pathologist, pathologist.pk, READY).exists() == ready
        assert worklist_cases(pathologist, pathologist.pk, HISTOLOGY).exists() != ready
        shown = figures(dashboard(client, supervisor))["work_by_stage"]
        assert shown["count"] == 1
        assert [row["code"] for row in shown["rows"] if row["count"]] == [stage]
        row = next(item for item in shown["rows"] if item["code"] == stage)
        assert listed(client, row["url"]) == 1
        assert listed(client, reverse("cases:list", query={"status": stage, "sort": "status"})) == 1
        review = client.get(reverse("signout:case", args=[case.pk]))
        assert review.status_code == 200 and review.context["case"].status == stage

    verify(ACCESSIONED)
    for part in cyto_parts:
        details(screener, part)
        done(histotechnologist, case, direct(screener, part, he))
    screen(screener, case)
    verify(IN_HISTOLOGY)
    screen(screener, case, "B-1")
    verify(READY_FOR_REVIEW)
    screen(screener, case, action="void", reason="Recorded in error.")
    verify(IN_HISTOLOGY)


def test_case_and_bench_queries_stay_constant_for_one_and_forty_marked_cases(
    client, accessioner, accession_args, nongyn, screener, supervisor, he
):
    client.force_login(supervisor)
    pages = [reverse(name) for name in ("dashboard", "cases:list", "histology:staining")]

    def read(number):
        counts = []
        for page in pages:
            with CaptureQueriesContext(connection) as queries:
                response = client.get(page)
            assert response.status_code == 200
            counts.append(len(queries))
            if page == pages[0]:
                stages = figures(response)["work_by_stage"]["rows"]
                assert next(s["count"] for s in stages if s["code"] == IN_HISTOLOGY) == number
            else:
                assert response.context["page_obj"].paginator.count == number
        return counts

    def add():
        made = accession_case(actor=accessioner, **accession_args(case_type=nongyn))
        direct(screener, made.parts.get(), he)

    add()
    read(1)
    first = read(1)
    for _ in range(39):
        add()
    assert read(40) == first
