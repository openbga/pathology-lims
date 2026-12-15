"""Receipt-month figures and drill-downs with the same recorded state."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from html import unescape
from threading import Event
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from django.db import connection, connections
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from cases.days import laboratory_date, laboratory_zone
from cases.tests.issued import cancel_case
from core import lab_profile, quality
from core.quality_views import INTRAOPERATIVE_OUTCOMES, INTRAOPERATIVE_TIMING
from histology.tests.conftest import demonstration_patient as demonstration_patient
from histology.tests.test_rejected_slides import seal
from intraoperative import quality as consultations
from intraoperative import selectors, services
from intraoperative.models import Kind, Outcome
from intraoperative.tests.factories import conversation, correlation, receipt, result
from reports import services as report_services
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import sign
from signout.diagnosis import save_diagnosis
from signout.services import assign_case
from signout.tests.conftest import gross_all
from tests.test_quality_indicators import PAGE, TICK, records, tables
from tests.test_quality_indicators import clock as clock
from tests.test_quality_indicators import laboratory as laboratory
from tests.test_quality_indicators import receive as receive

pytestmark = pytest.mark.django_db
MINUTE = timedelta(minutes=1)
NOTICE = b'id="quality-reading-changed"'


@pytest.fixture
def admin(make_user):
    return make_user("quality-target-admin", "admin")


@pytest.fixture
def review(client, supervisor, lab):
    client.force_login(supervisor)
    return client


@pytest.fixture
def target(admin, lab):
    def set_minutes(minutes):
        return lab_profile.save_intraoperative_report_limit(
            actor=admin, minutes=minutes, reason="Synthetic reporting target"
        )

    set_minutes(10)
    return set_minutes


@pytest.fixture
def assigned_case(receive, supervisor, signer):
    def make(received_at, **kwargs):
        case = receive(received_at, **kwargs)
        assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
        return case

    return make


def row(series, metric, received_at):
    key = laboratory_date(received_at).strftime("%Y-%m")
    return next(entry for entry in series[metric] if entry["month"].key == key)


def check_outcomes(client, entry, **wanted):
    for cohort in consultations.OUTCOME_COHORTS:
        records(client, entry[cohort], wanted.get(cohort, 0))


def changed_list(response, metric, count):
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert response.context["page_obj"].paginator.count == count
    start = response.content.index(NOTICE)
    end = response.content.index(b'class="vr-grid-toolbar"')
    text = response.content[start:end].decode()
    assert 'role="status"' in text and "List changed" in text
    assert "The original count may differ." in text
    assert f'<a href="{PAGE}#{metric}">Calculate again</a>' in text


def test_receipt_month_exact_elapsed_and_corrections(review, assigned_case, signer, target, clock):
    boundary = quality.months(timezone.now())[1].start
    at = boundary - 5 * MINUTE
    case = assigned_case(at - MINUTE)
    exact = receipt(signer, case, received_at=at)
    late = receipt(signer, case, received_at=boundary)
    waiting = receipt(signer, case, received_at=boundary)
    exact_call = conversation(signer, case, occurred_at=at + 10 * MINUTE)
    exact_result = result(signer, exact, call_id=exact_call.pk)
    late_call = conversation(signer, case, occurred_at=boundary + 10 * MINUTE + TICK)
    result(signer, late, call_id=late_call.pk)
    initial_cutoff = timezone.now()
    clock(exact_result.recorded_at - TICK)
    before_result = row(tables(review), INTRAOPERATIVE_TIMING, at)
    records(review, before_result["awaiting-report"], 1)
    clock(exact_result.recorded_at)
    records(review, row(tables(review), INTRAOPERATIVE_TIMING, at)["within"], 1)
    clock(initial_cutoff)

    initial = tables(review)
    prior = row(initial, INTRAOPERATIVE_TIMING, at)
    later = row(initial, INTRAOPERATIVE_TIMING, boundary)
    assert [link["count"] for link in prior["cells"]] == [1, 1, 0, 1]
    assert [link["count"] for link in later["cells"]] == [2, 1, 1, 0]
    assert prior["rate"] == Decimal("100.0") and later["rate"] == Decimal("0.0")
    assert records(review, prior["within"], 1)[0]["reported_at"] == at + 10 * MINUTE
    assert {found["consultation_number"] for found in records(review, later["all"], 2)} == {
        late.entry.number,
        waiting.entry.number,
    }
    assert (
        records(review, later["awaiting-report"], 1)[0]["consultation_number"]
        == waiting.entry.number
    )
    records(review, later["within"], 0)
    check_outcomes(
        review, row(initial, INTRAOPERATIVE_OUTCOMES, boundary), **{"awaiting-correlation": 2}
    )
    query = parse_qs(urlsplit(prior["within"]["url"]).query)
    reading = query["reading"][0]
    assert re.fullmatch(r"[\w-]{43}\.[\w-]{43}", reading, re.ASCII)
    assert query == {
        "at": [initial_cutoff.isoformat().replace("+00:00", "Z")],
        "minutes": ["10"],
        "reading": [reading],
    }
    assert NOTICE not in review.get(prior["within"]["url"]).content
    assert NOTICE not in review.get(later["all"]["url"] + "&sort=reported&q=absent").content

    corrected_call = conversation(
        signer,
        case,
        supersedes_id=exact_call.pk,
        occurred_at=at + 11 * MINUTE,
        reason="Correct synthetic communication time.",
    )
    clock(timezone.now())
    latest = row(tables(review), INTRAOPERATIVE_TIMING, at)
    records(review, latest["awaiting-report"], 1)
    records(review, latest["reported"], 0)
    records(review, prior["within"], 1)

    result(signer, exact, call_id=corrected_call.pk, reason="Confirm the corrected call.")
    services.correct(
        actor=signer,
        case_id=case.pk,
        entry_id=exact.entry_id,
        kind=exact.kind,
        received_at=boundary,
        received_by_id=signer.pk,
        reason="Correct synthetic receipt to the next month.",
        seen=selectors.review(signer, case.pk, "correct", exact.entry_id).seen,
    )
    clock(timezone.now())
    final = tables(review)
    assert row(final, INTRAOPERATIVE_TIMING, at)["rate"] is None
    current_month = row(final, INTRAOPERATIVE_TIMING, boundary)
    assert [link["count"] for link in current_month["cells"]] == [3, 1, 2, 0]
    records(review, prior["within"], 1)

    future = quality.months(initial_cutoff)[0].end + timedelta(days=32)
    clock(future)
    assert records(review, prior["within"], 1)[0]["consultation_number"] == exact.entry.number
    assert NOTICE not in review.get(prior["within"]["url"]).content


def test_spring_clock_change_uses_utc(review, assigned_case, signer, target, clock):
    now = timezone.now()
    today = laboratory_date(now)
    march = date(today.year - (today.month <= 3), 3, 1)
    second_sunday = march + timedelta(days=(6 - march.weekday()) % 7 + 7)
    at = datetime.combine(second_sunday, datetime.min.time(), tzinfo=laboratory_zone()).replace(
        hour=1, minute=55
    )
    case = assigned_case(at.astimezone(UTC) - MINUTE)
    received = receipt(signer, case, received_at=at)
    reported = at.astimezone(UTC) + 10 * MINUTE
    result(signer, received, call_id=conversation(signer, case, occurred_at=reported).pk)
    clock(timezone.now())

    within = row(tables(review), INTRAOPERATIVE_TIMING, at)["within"]
    evidence = records(review, within, 1)[0]
    assert "01:55:00 EST" in evidence["received_text"]
    assert "03:05:00 EDT" in evidence["reported_text"]


def test_unset_hidden_target_stale_links_exclusions_and_authority(
    review,
    receive,
    supervisor,
    accessioner,
    lab,
    target,
    clock,
    demonstration_patient,
    make_user,
    admin,
    clinic,
):
    at = timezone.now() - timedelta(hours=2)
    ordinary_case = receive(at)
    ordinary = receipt(accessioner, ordinary_case)
    voided = receipt(accessioner, ordinary_case)
    services.void(
        actor=accessioner,
        case_id=ordinary_case.pk,
        entry_id=voided.entry_id,
        seen=selectors.review(accessioner, ordinary_case.pk, "void", voided.entry_id).seen,
        reason="Synthetic duplicate entry.",
    )
    demonstration_case = receive(at, patient=demonstration_patient, demonstration=True)
    receipt(accessioner, demonstration_case)
    clock(timezone.now())

    outcomes = row(tables(review), INTRAOPERATIVE_OUTCOMES, at)
    check_outcomes(review, outcomes, **{"awaiting-correlation": 1})
    assert (
        records(review, outcomes["awaiting-correlation"], 1)[0]["consultation_number"]
        == ordinary.entry.number
    )
    seal(lab, supervisor)
    live = tables(review)
    timed = row(live, INTRAOPERATIVE_TIMING, at)
    outcome = row(live, INTRAOPERATIVE_OUTCOMES, at)["awaiting-correlation"]
    assert sum(found["demonstration"] for found in records(review, timed["all"], 2)) == 1

    cancel_case(actor=supervisor, case_id=ordinary_case.pk, reason="Synthetic cancellation.")
    response = review.get(timed["all"]["url"])
    assert response.context["page_obj"].paginator.count == 1
    changed_list(response, INTRAOPERATIVE_TIMING, 1)
    assert re.search(rb"of <strong>1</strong> consultation\b", response.content)
    assert ordinary_case.number.encode() not in response.content
    filtered = review.get(timed["all"]["url"] + "&q=absent")
    assert filtered.context["clear_url"] == timed["all"]["url"]
    target(20)
    stale = review.get(timed["all"]["url"])
    assert stale.status_code == 409 and b"intraoperative reporting target" in stale.content
    assert review.get(filtered.context["clear_url"]).status_code == 409
    target(None)
    assert INTRAOPERATIVE_TIMING not in tables(review)
    assert review.get(timed["all"]["url"]).status_code == 409
    assert review.get(outcome["url"]).context["page_obj"].paginator.count == 1
    changed_list(review.get(outcome["url"]), INTRAOPERATIVE_OUTCOMES, 1)
    assert review.get(outcome["url"].split("?")[0]).status_code == 400
    for suffix in ("&at=wrong", "&minutes=10"):
        assert review.get(outcome["url"] + suffix).status_code == 400

    for reader in (admin, supervisor):
        review.force_login(reader)
        assert review.get(outcome["url"]).status_code == 200
    for reader in (
        accessioner,
        make_user("quality-another-role", "pathologist"),
        make_user("quality-portal", client=clinic),
    ):
        review.force_login(reader)
        assert review.get(PAGE).status_code == review.get(outcome["url"]).status_code == 403
    review.force_login(supervisor)
    supervisor.groups.clear()
    assert review.get(outcome["url"]).status_code == 403


def test_signed_categories_and_frozen_report_times(
    review, drafted, signer, target, clock, synthetic_pdf
):
    at = drafted.received_at
    entries = {}
    for outcome in Outcome:
        received = receipt(signer, drafted)
        reported = result(signer, received)
        correlation(signer, reported, outcome=outcome)
        entries[outcome] = (received, reported)
    clock(timezone.now())
    initial = row(tables(review), INTRAOPERATIVE_OUTCOMES, at)
    check_outcomes(review, initial, **{"awaiting-correlation": 4})

    sign(signer, drafted)
    clock(timezone.now())
    signed = row(tables(review), INTRAOPERATIVE_OUTCOMES, at)
    check_outcomes(review, signed, **dict.fromkeys(Outcome.values, 1))
    records(review, initial["awaiting-correlation"], 4)
    assert NOTICE not in review.get(initial["awaiting-correlation"]["url"]).content
    for outcome, (received, reported) in entries.items():
        selected = signed[outcome]
        assert records(review, selected, 1)[0]["consultation_number"] == received.entry.number
        page = review.get(selected["url"])
        assert reported.preliminary.encode() not in page.content
        assert reported.call.message.encode() not in page.content
        assert b"Zzcasefamily" not in page.content and b"Qqcasegiven" not in page.content

    _, reported = entries[Outcome.AGREEMENT]
    conversation(
        signer,
        drafted,
        supersedes_id=reported.call_id,
        occurred_at=at + 11 * MINUTE,
        reason="Correct the synthetic conversation after signing.",
    )
    clock(timezone.now())
    changed = row(tables(review), INTRAOPERATIVE_TIMING, at)
    assert changed["within"]["count"] == 4
    assert {found["reported_at"] for found in records(review, changed["reported"], 4)} == {at}


def test_amendment_replaces_signed_outcome_and_time_for_new_calculations(
    review, assigned_case, assistant, signer, target, clock, synthetic_pdf
):
    at = quality.months(timezone.now())[1].start + timedelta(days=8)
    case = assigned_case(at)
    gross_all(assistant, case)
    save_diagnosis(
        actor=signer, case_id=case.pk, parts=[case.parts.get().pk], text="Synthetic final wording."
    )
    received = receipt(signer, case)
    reported = result(signer, received)
    correlation(signer, reported)
    original = sign(signer, case)
    clock(timezone.now())
    signed = tables(review)
    before = row(signed, INTRAOPERATIVE_OUTCOMES, at)
    records(review, before["agreement"], 1)
    corrected = conversation(
        signer,
        case,
        supersedes_id=reported.call_id,
        occurred_at=at + 11 * MINUTE,
        reason="Correct the synthetic conversation after signing.",
    )
    number = received.entry.number
    changed = amendment(
        signer,
        case,
        original,
        values=(
            (f"intraoperative:{number}:call", str(corrected.sequence)),
            (f"intraoperative:{number}:outcome", Outcome.MINOR),
        ),
    )
    addendum(signer, case, changed)
    clock(timezone.now())
    amended = tables(review)
    check_outcomes(review, row(amended, INTRAOPERATIVE_OUTCOMES, at), minor=1)
    records(review, before["agreement"], 1)
    timing = row(amended, INTRAOPERATIVE_TIMING, at)
    records(review, timing["within"], 0)
    assert records(review, timing["reported"], 1)[0]["reported_at"] == corrected.occurred_at
    earlier_timing = row(signed, INTRAOPERATIVE_TIMING, at)
    assert records(review, earlier_timing["within"], 1)[0]["reported_at"] == at
    assert NOTICE not in review.get(earlier_timing["within"]["url"]).content


@pytest.mark.django_db(transaction=True)
def test_signature_in_progress_during_calculation(
    review, drafted, signer, target, synthetic_pdf, monkeypatch
):
    correlation(signer, result(signer, receipt(signer, drafted)))
    ready, proceed = Event(), Event()
    render = report_services.render_pdf

    def controlled_pdf(document):
        # Signing has read the signature time but has not committed its version.
        ready.set()
        assert proceed.wait(60)
        return render(document)

    def issue():
        try:
            return sign(signer, drafted)
        finally:
            connections.close_all()

    monkeypatch.setattr(report_services, "render_pdf", controlled_pdf)
    with ThreadPoolExecutor(max_workers=1) as pool:
        writing = pool.submit(issue)
        try:
            assert ready.wait(60)
            initial = tables(review)
            outcomes = row(initial, INTRAOPERATIVE_OUTCOMES, drafted.received_at)
            timing = row(initial, INTRAOPERATIVE_TIMING, drafted.received_at)
            pending = outcomes["awaiting-correlation"]
            assert pending["count"] == 1 and outcomes["agreement"]["count"] == 0
            before = review.get(pending["url"])
            assert before.context["page_obj"].paginator.count == 1
            assert NOTICE not in before.content
        finally:
            proceed.set()
        issued = writing.result(60)

    assert issued.signed_at <= before.context["cutoff"]
    changed_list(review.get(pending["url"]), INTRAOPERATIVE_OUTCOMES, 0)
    changed_list(review.get(outcomes["agreement"]["url"]), INTRAOPERATIVE_OUTCOMES, 1)
    # The timing rows have exactly the same identity, time and count. Only their
    # signed outcome differs, and even a search with no results must warn.
    for cohort in ("all", "reported", "within"):
        assert timing[cohort]["count"] == 1
        changed_list(review.get(timing[cohort]["url"]), INTRAOPERATIVE_TIMING, 1)
    filtered = review.get(timing["all"]["url"] + "&q=absent&sort=reported&per_page=50")
    changed_list(filtered, INTRAOPERATIVE_TIMING, 0)
    assert filtered.context["clear_url"] == timing["all"]["url"]
    changed_list(review.get(filtered.context["clear_url"]), INTRAOPERATIVE_TIMING, 1)
    assert NOTICE not in review.get(timing["awaiting-report"]["url"]).content
    current = row(tables(review), INTRAOPERATIVE_OUTCOMES, drafted.received_at)
    assert current["agreement"]["count"] == 1
    assert NOTICE not in review.get(current["agreement"]["url"]).content


def test_replacement_and_report_time_change_even_when_count_stays_equal(
    review, assigned_case, signer, target, clock
):
    at = timezone.now() - timedelta(hours=2)
    case = assigned_case(at)
    first = receipt(signer, case)
    # Keep the same cutoff after both writes, as if they committed late.
    cutoff = timezone.now() + timedelta(hours=1)
    clock(cutoff)
    original = row(tables(review), INTRAOPERATIVE_OUTCOMES, at)["awaiting-correlation"]
    replacement = services.correct(
        actor=signer,
        case_id=case.pk,
        entry_id=first.entry_id,
        kind=Kind.FROZEN,
        received_at=at,
        received_by_id=signer.pk,
        reason="Correct the synthetic consultation type.",
        seen=selectors.review(signer, case.pk, "correct", first.entry_id).seen,
    )
    assert replacement.recorded_at < cutoff and original["count"] == 1
    changed_list(review.get(original["url"]), INTRAOPERATIVE_OUTCOMES, 1)
    latest = row(tables(review), INTRAOPERATIVE_OUTCOMES, at)["awaiting-correlation"]
    assert NOTICE not in review.get(latest["url"]).content
    reported = result(signer, replacement, deferred=True)
    assert reported.recorded_at < cutoff and latest["count"] == 1
    changed_list(review.get(latest["url"]), INTRAOPERATIVE_OUTCOMES, 1)


def test_reading_binds_the_selection_even_for_an_empty_month(review, target, clock, settings):
    cutoff = timezone.now()
    clock(cutoff)
    series = tables(review)
    month, previous = series[INTRAOPERATIVE_TIMING][1:3]
    url = month["all"]["url"]
    query = parse_qs(urlsplit(url).query)
    reading = query["reading"][0]
    assert query["minutes"] == ["10"]
    assert NOTICE not in review.get(url).content
    assert reading not in previous["all"]["url"]
    assert reading not in month["reported"]["url"]
    old_at = quote(query["at"][0])
    different_at = quote((cutoff - TICK).isoformat().replace("+00:00", "Z"))
    for edited in (
        url.replace("&reading=" + reading, ""),
        url.replace(reading, "invalid"),
        url.replace(reading, ("A" if reading[0] != "A" else "B") + reading[1:]),
        url + "&reading=" + reading,
        url.replace(old_at, different_at),
        url.replace(month["month"].key, previous["month"].key),
        url.replace("/all/", "/reported/"),
        url.replace("minutes=10", "minutes=20"),
        url.replace("/intraoperative-timing/all/", "/intraoperative-outcomes/agreement/").replace(
            "&minutes=10", ""
        ),
    ):
        assert review.get(edited).status_code == 400
    settings.TIME_ZONE = "America/Chicago"
    assert review.get(url).status_code == 400


def test_aggregate_and_list_queries_stay_flat_with_more_consultations(
    review, receive, supervisor, accessioner, target, clock
):
    at = timezone.now() - timedelta(hours=3)
    receipt(accessioner, receive(at))

    def cost(total):
        cutoff = timezone.now()
        clock(cutoff)
        scope = quality.reading(supervisor, cutoff)
        for aggregate in (consultations.timing_counts, consultations.outcome_counts):
            with CaptureQueriesContext(connection) as queries:
                assert len(aggregate(scope)) == 13
            assert len(queries) == 1 and "COUNT(" in queries[0]["sql"]
            assert '"intraoperative_receipt"."received_at" >=' in queries[0]["sql"]
            assert '"intraoperative_receipt"."received_at" <' in queries[0]["sql"]
        with CaptureQueriesContext(connection) as page_queries:
            pending = row(tables(review), INTRAOPERATIVE_OUTCOMES, at)["awaiting-correlation"]
        with CaptureQueriesContext(connection) as list_queries:
            first = records(review, pending, total)
        assert len(first) == min(25, total)
        return len(page_queries), len(list_queries), pending

    # The first page render can initialize preference and role metadata.
    clock(timezone.now())
    tables(review)
    first = cost(1)
    for _ in range(39):
        receipt(accessioner, receive(at))
    many = cost(40)
    assert many[:2] == first[:2]
    second_page = review.get(many[2]["url"] + "&page=2")
    assert len(second_page.context["page_obj"]) == 15
    assert b"of <strong>40</strong> consultations" in second_page.content
    number = second_page.context["page_obj"][0]["case_number"]
    filtered = review.get(many[2]["url"] + "&q=" + number)
    assert b"of <strong>1</strong> consultation matching filters" in filtered.content
    assert NOTICE not in filtered.content
    assert NOTICE not in second_page.content
    query = parse_qs(urlsplit(many[2]["url"]).query)
    text = unescape(second_page.content.decode())
    assert text.count(f'name="reading" value="{query["reading"][0]}"') == 2
    links = re.findall(r'href="(\?[^"]+)"', text)
    grid_links = [parse_qs(link[1:]) for link in links if "sort=" in link or "page=" in link]
    assert any("sort" in link for link in grid_links)
    assert any("page" in link for link in grid_links)
    assert all(query.items() <= link.items() for link in grid_links)
