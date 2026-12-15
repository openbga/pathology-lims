"""The released primary, issued choice history and current associations decide outcomes."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.db import connection

from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from cytology import correlation_selectors
from cytology.correlation import record_review
from cytology.primary import record_primary
from histology.tests.conftest import he as he
from reports.models import GynecologyRelease
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.gynecology_helpers import issue
from reports.tests.test_review_round1_handoffs import WAIT, submit

from .correlation_helpers import correlation_cases as correlation_cases
from .primary_helpers import choices, form, ready_case, revise, screen
from .rescreen_helpers import authorize, configure, decide, draw, rescreen
from .test_correlation import form as review_form
from .test_statistics import annual, comparison
from .workload_helpers import admin as admin
from .workload_helpers import reviewer as reviewer

pytestmark = pytest.mark.django_db


def categories(reading):
    return [
        (r.code, r.label, r.screener_count, r.laboratory_count)
        for r in reading.reported
        if r.key == "category"
    ]


def change_to(choice):
    return [("gynecology:interpretation", str(choice.pk))]


def test_status_is_the_issued_case_choice_independent_of_part_adequacy_or_live_settings(
    correlation_cases,
    supervisor,
    screener,
    signer,
    reviewer,
    accessioner,
    accession_args,
    histotechnologist,
    he,
):
    initial, adequacy = choices(supervisor, suffix="U", is_negative=False, allow_release=False)
    marked = revise(supervisor, initial, is_unsatisfactory=True)
    case = ready_case(accessioner, accession_args, screener, histotechnologist, he)
    submission = form(screener, case, marked, adequacy)
    submission["adequacies"][case.parts.last().pk] = correlation_cases.adequacy.pk
    record_primary(**submission)
    effective = revise(supervisor, marked, position=4)
    correlation_cases.assign(case)
    issue(signer, case)
    assert GynecologyRelease.objects.get().effective_interpretation == effective
    later = revise(supervisor, effective, wording="Revised example", is_unsatisfactory=False)
    another = correlation_cases.examined()
    screen(screener, another, later, adequacy)
    correlation_cases.assign(another)
    issue(signer, another)
    revise(supervisor, later, wording="Unused wording", is_unsatisfactory=None)
    correlation_cases.flagged()
    reading = annual(reviewer)
    assert comparison(reading, "reported") == [("screener", 3, 3)]
    assert comparison(reading, "specimens") == [("screener", 4, 4)]
    assert comparison(reading, "unsatisfactory") == [("screener", 1, 1)]
    assert comparison(reading, "unknown") == [("screener", 1, 1)]
    assert categories(reading) == [
        (c.code, c.wording, 1, 1) for c in (correlation_cases.flagged_choice, marked, later)
    ]


def test_only_latest_issued_interpretation_changes_category_even_on_an_addendum(
    correlation_cases, reviewer, signer, supervisor
):
    original = correlation_cases.flagged()
    case = original.report.case
    supplementary = addendum(signer, case, original)
    choice, _ = choices(supervisor, suffix="U", is_negative=False, allow_release=False)
    marked = revise(supervisor, choice, is_unsatisfactory=True)
    negative = correlation_cases.negative_choice
    saved(signer, case, supplementary, values=change_to(negative))
    assert comparison(annual(reviewer), "negative") == [("screener", 0, 0)]
    replacement = amendment(signer, case, supplementary, values=change_to(marked))
    unrelated = amendment(signer, case, replacement)
    revise(supervisor, marked, is_unsatisfactory=False)
    reading = annual(reviewer)
    assert categories(reading) == [(marked.code, marked.wording, 1, 1)]
    assert comparison(reading, "unsatisfactory") == [("screener", 1, 1)]
    amendment(signer, case, unrelated, values=change_to(negative))
    reading = annual(reviewer)
    assert categories(reading) == [(negative.code, negative.wording, 1, 1)]
    assert comparison(reading, "negative") == [("screener", 1, 1)]
    assert comparison(reading, "unsatisfactory") == [("screener", 0, 0)]
    assert comparison(reading, "unknown") == [("screener", 1, 1)]


@pytest.mark.parametrize(
    "decision", ["accepted", "retained", "negative", "corrected", "void", "prior"]
)
def test_change_from_negative_follows_only_the_linked_result_and_final_decision(
    correlation_cases, screener, reviewer, signer, supervisor, make_user, admin, decision
):
    configure(admin, 100)
    independent = authorize(make_user("independent", "billing"))
    case = correlation_cases.examined()
    negative = correlation_cases.negative_choice
    destination = correlation_cases.flagged_choice
    screen(screener, case, negative, correlation_cases.adequacy)
    draw(independent, case)
    if decision == "negative":
        destination, _ = choices(supervisor, suffix="ALT", allow_release=False)
    if decision == "prior":
        correction = choices(supervisor, suffix="ALT", is_negative=False, allow_release=False)
        screen(screener, case, *correction, action="correct", reason="Corrected category.")
    rescreen(independent, case, destination)
    pending = annual(reviewer)
    assert comparison(pending, "examined") == [("independent", 1, 1), ("screener", 1, 1)]
    assert comparison(pending, "specimens") == [("independent", 0, 1), ("screener", 1, 1)]
    assert comparison(pending, "changed") == [("", None, 0)]
    if decision == "corrected":
        rescreen(independent, case, negative, action="correct")
    elif decision == "void":
        rescreen(independent, case, action="void")
        rescreen(independent, case, negative)
    elif decision == "retained":
        decide(reviewer, case, destination)
    selected = negative if decision in {"retained", "corrected", "void"} else destination
    decide(reviewer, case, selected)
    if decision == "accepted":
        revise(supervisor, destination, position=3)
    correlation_cases.assign(case)
    released = issue(signer, case)
    reading = annual(reviewer)
    assert categories(reading) == [(selected.code, selected.wording, 1, 1)]
    expected = int(decision == "accepted")
    assert comparison(reading, "changed") == [("screener", expected, expected)]
    assert comparison(reading, "reported") == [("screener", 1, 1)]
    if decision == "accepted":
        amendment(signer, case, released, values=change_to(negative))
        updated = annual(reviewer)
        assert comparison(updated, "changed") == [("screener", 1, 1)]
        assert comparison(updated, "negative") == [("screener", 1, 1)]


def histology(reader):
    reading = annual(reader)
    return tuple(comparison(reading, key)[0][2] for key in ("histology", "pending", "discrepant"))


def test_current_histology_heads_collapse_by_case_and_exclude_lookback_and_retired_origins(
    correlation_cases, signer, reviewer
):
    prior = correlation_cases.negative()
    flagged = correlation_cases.flagged()
    assert histology(reviewer) == (0, 0, 0)
    record_review(**review_form(signer, (flagged, prior)))
    assert histology(reviewer) == (0, 0, 0)
    first = correlation_cases.surgery()
    second = correlation_cases.surgery()
    page = correlation_selectors.trigger(reviewer, flagged.pk)
    assert {p.peer_id for p in page.peers if p.current and p.kind == "histology"} == {
        first.pk,
        second.pk,
    }
    assert histology(reviewer) == (0, 1, 0)
    record_review(**review_form(signer, (flagged, first), outcome="unrelated", cause="Unrelated."))
    assert histology(reviewer) == (0, 1, 0)
    record_review(**review_form(signer, (flagged, first), reason="New evidence."))
    assert histology(reviewer) == (1, 0, 0)
    for peer, outcome in ((first, "minor"), (second, "major")):
        record_review(
            **review_form(
                signer,
                (flagged, peer),
                outcome=outcome,
                cause="Private example.",
                affects_care=False,
                reason="Reconsidered." if peer == first else "",
            )
        )
    assert histology(reviewer) == (1, 0, 1)
    for peer in (first, second):
        record_review(**review_form(signer, (flagged, peer), reason="Updated assessment."))
    assert histology(reviewer) == (1, 0, 0)
    case = flagged.report.case
    away = amendment(signer, case, flagged, values=change_to(correlation_cases.negative_choice))
    assert histology(reviewer) == (0, 0, 0)
    amendment(signer, case, away, values=change_to(correlation_cases.flagged_choice))
    assert histology(reviewer) == (0, 1, 0)


def test_signed_histology_after_merge_requires_access_to_both_cases(
    correlation_cases, signer, reviewer, supervisor, patient, duplicate, monkeypatch
):
    flagged = correlation_cases.flagged()
    surgery = correlation_cases.surgery(patient=duplicate)
    assert histology(reviewer) == (0, 0, 0)
    merge(supervisor, duplicate, patient)
    assert histology(reviewer) == (0, 1, 0)
    record_review(**review_form(signer, (flagged, surgery)))
    assert histology(reviewer) == (1, 0, 0)
    scope = correlation_selectors.readable_cases
    for hidden in (flagged, surgery):
        monkeypatch.setattr(
            correlation_selectors,
            "readable_cases",
            lambda user, pk=hidden.report.case_id: scope(user).exclude(pk=pk),
        )
        assert histology(reviewer) == (0, 0, 0)


@pytest.mark.django_db(transaction=True)
def test_review_committed_between_counts_is_visible_only_on_the_next_reading(
    correlation_cases, signer, reviewer
):
    pair = correlation_cases.flagged(), correlation_cases.surgery()
    record = partial(record_review, **review_form(signer, pair))
    committed = []

    def after_activity(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if "cytology_workload_slides" in sql:
            with ThreadPoolExecutor(max_workers=1) as pool:
                _, future = submit(pool, record)
                committed.append(future.result(timeout=WAIT))
        return result

    with connection.execute_wrapper(after_activity):
        assert histology(reviewer) == (0, 1, 0)
    assert len(committed) == 1
    assert histology(reviewer) == (1, 0, 0)
