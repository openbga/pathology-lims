"""Each significant finding belongs to its flagging month and its history at that cutoff."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.models import Case
from cases.tests.test_correction_services import cancel, move
from cases.tests.test_correction_services import other_patient as other_patient
from core import quality
from core.models import AccessRecord
from histology.tests.test_rejected_slides import seal
from reports import calls
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.test_call_history import raising, recording, retracting, voiding
from requisitions.tests.conftest import *  # noqa: F403 - synthetic case workflow fixtures
from requisitions.tests.helpers import raised
from signout.services import assign_case
from tests.test_quality_indicators import PAGE, TICK, moment, records, tables
from tests.test_quality_indicators import clock as clock
from tests.test_quality_indicators import issue_report as issue_report
from tests.test_quality_indicators import laboratory as laboratory
from tests.test_quality_indicators import receive as receive
from tests.test_quality_indicators import review as review

pytestmark = pytest.mark.django_db
HOUR = timedelta(hours=1)
COHORTS = ("all", "communicated", "outstanding")


@pytest.fixture
def log_case(receive, supervisor, signer):
    def make(**options):
        case = receive(moment(2, 1), **options)
        assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
        return case

    return make


def logged(at, action, values):
    with patch.object(calls, "_now", return_value=at):
        return action(**values)


@pytest.fixture
def flag(signer):
    def make(case, at):
        return logged(at, calls.raise_finding, raising(signer, case))

    return make


@pytest.fixture
def call(accessioner, participant):
    def make(case, at, flag=None, **changes):
        values = recording(accessioner, case, participant, flag=flag, **changes)
        return logged(at, calls.record_call, values)

    return make


def lists(review, row, communicated, outstanding):
    """Compare all three counts and every linked flag, even when a count is zero."""
    for cohort, expected in (
        ("all", [*communicated, *outstanding]),
        ("communicated", communicated),
        ("outstanding", outstanding),
    ):
        page = records(review, row[cohort], len(expected))
        assert {(r["case_pk"], r["sequence"]) for r in page} == {
            (finding.case_id, finding.sequence) for finding in expected
        }


def test_communication_at_month_close_uses_only_eligible_revisions_and_explicit_links(
    review, log_case, signer, flag, call, lab
):
    lab.case_delay_days = None
    lab.save(update_fields=["case_delay_days"])
    case = log_case()
    start, close = moment(3, 1), moment(4, 1)
    previous = flag(case, start - TICK)
    first, second, late, withdrawn, last = [flag(case, start) for _ in range(5)]
    call(case, start)  # An ordinary communication answers none of the flags.
    original = call(case, start + HOUR, first)
    other = call(case, start + 2 * HOUR, first)
    wrong = call(case, start + 3 * HOUR, second)
    corrected = call(case, start + 4 * HOUR, prior=original, read_back=True)
    logged(start + 5 * HOUR, calls.void_call, voiding(signer, wrong))
    call(case, start + 6 * HOUR, withdrawn)
    logged(start + 7 * HOUR, calls.retract_finding, retracting(signer, withdrawn))
    call(case, start + 8 * HOUR, last)
    at_end = flag(case, close - TICK)
    april = flag(case, close)
    # Only the original March entries qualify. A late entry can describe a March encounter.
    logged(close, calls.void_call, voiding(signer, corrected))
    logged(close, calls.retract_finding, retracting(signer, last))
    call(case, close, at_end)
    call(case, close + TICK, late, occurred_at=start)
    logged(close + 2 * TICK, calls.retract_finding, retracting(signer, late))
    call(case, close + HOUR, prior=other, method="in_person")
    call(case, close + 2 * HOUR, april)

    with timezone.override("Asia/Tokyo"):
        current, march, february, empty = tables(review)["findings"][:4]
        lists(review, march, [first, last], [second, late, at_end])
        assert march["median_hours"] == Decimal("4.5")
        rows = records(review, march["communicated"], 2)
        assert [item["first_call"] for item in rows] == [start + HOUR, start + 8 * HOUR]
        lists(review, current, [april], [])
        assert current["median_hours"] == Decimal("2.0")
        lists(review, february, [], [previous])
        lists(review, empty, [], [])
        assert february["median_hours"] is None and empty["median_hours"] is None
        assert "days=" not in current["all"]["url"] and "?" not in march["all"]["url"]


def test_exact_median_counts_elapsed_hours_through_dst_and_rounds_only_once(
    review, log_case, flag, call
):
    case = log_case()
    start = moment(3, 10, 1, 30)
    one, two, three, four = [flag(case, start) for _ in range(4)]
    call(case, start, one)
    assert tables(review)["findings"][1]["median_hours"] == Decimal("0.0")
    # The skipped hour leaves 2.1 elapsed hours less one microsecond. Averaging
    # with zero gives just below 1.05. Rounding either input first would give 1.1.
    call(case, moment(3, 10, 4, 36) - TICK, two)
    assert tables(review)["findings"][1]["median_hours"] == Decimal("1.0")
    call(case, start + 3 * HOUR, three)
    assert tables(review)["findings"][1]["median_hours"] == Decimal("2.1")
    call(case, start + 5 * HOUR, four)
    # The middle pair are just below 2.1 and exactly 3.0.
    assert tables(review)["findings"][1]["median_hours"] == Decimal("2.5")
    even = log_case()
    at = moment(4, 1)
    left, right = flag(even, at), flag(even, at)
    call(even, at + HOUR, left)
    call(even, at + HOUR + timedelta(minutes=6), right)
    assert tables(review)["findings"][0]["median_hours"] == Decimal("1.1")


def test_saved_instant_freezes_retractions_voids_corrections_and_reentry(
    review, clock, log_case, flag, call, signer
):
    case = log_case()
    start, cutoff = moment(4, 11, 10), moment(4, 11, 12) + TICK
    clock(cutoff)
    one, two, three = [flag(case, start) for _ in range(3)]
    first = call(case, start + HOUR, one)
    tied = call(case, start + HOUR, one)
    logged(cutoff - TICK, calls.void_call, voiding(signer, first))
    before = tables(review)["findings"][0]
    assert before["median_hours"] == Decimal("1.0")
    corrected = call(case, cutoff, prior=tied, read_back=True)
    logged(cutoff, calls.void_call, voiding(signer, corrected))
    logged(cutoff, calls.retract_finding, retracting(signer, three))
    call(case, cutoff, two)
    new = flag(case, cutoff)
    lists(review, tables(review)["findings"][0], [one], [two, three])
    clock(cutoff + TICK)
    lists(review, tables(review)["findings"][0], [two], [one, new])
    call(case, cutoff + TICK, one)
    clock(cutoff + 2 * TICK)
    changed = tables(review)["findings"][0]
    lists(review, changed, [one, two], [new])
    assert changed["median_hours"] == Decimal("2.0")
    clock(moment(5, 1))
    lists(review, before, [one], [two, three])
    lists(review, tables(review)["findings"][1], [one, two], [new])
    assert records(review, before["communicated"], 1)[0]["first_call"] == first.recorded_at
    saved = review.get(before["all"]["url"])
    assert saved.context["month"].end == cutoff
    assert b"2024-04-11 12:00:00.000001 EDT" in saved.content


def test_first_instant_of_month_and_repeated_laboratory_hour(review, clock, log_case, flag, call):
    case = log_case()
    start = moment(11, 1)
    earlier = flag(case, start - TICK)
    first = flag(case, start)
    clock(start)
    november, october = tables(review)["findings"][:2]
    lists(review, november, [], [])
    lists(review, october, [], [earlier])
    repeated = moment(11, 3, 1, 30)
    second = flag(case, repeated)
    call(case, repeated + HOUR, second)
    clock(repeated + HOUR + TICK)
    row = tables(review)["findings"][0]
    lists(review, row, [second], [first])
    assert row["median_hours"] == Decimal("1.0")
    listed = review.get(row["communicated"]["url"]).content
    assert b"01:30 EDT" in listed and b"01:30 EST" in listed
    lists(review, november, [], [])


def test_moved_held_and_signed_cases_keep_each_flag_once_but_cancellation_removes_it(
    review,
    supervisor,
    patient,
    other_patient,
    log_case,
    flag,
    call,
    issue_report,
    signer,
    accessioner,
    reason,
):
    moved = log_case()
    held = log_case()
    signed, original = issue_report(moment(2, 1), moment(3, 1))
    when = moment(4, 1)
    old = flag(moved, when)
    answered = flag(moved, when)
    call(moved, when, answered)
    move(supervisor, moved, patient, other_patient)
    new = flag(moved, when)
    call(moved, when, new)
    raised(accessioner, held, reason)
    pending = flag(held, when)
    issued = flag(signed, when)
    with patch("reports.services._database_clock", return_value=when + HOUR):
        addendum(signer, signed, original)
    call(signed, when + 2 * HOUR, issued)
    current = tables(review)["findings"][0]
    lists(review, current, [answered, new, issued], [old, pending])
    cancel(supervisor, moved)
    lists(review, tables(review)["findings"][0], [issued], [pending])
    saved = review.get(current["outstanding"]["url"]).context["page_obj"]
    assert saved.paginator.count == 1 and saved[0]["case_pk"] == held.pk


def test_current_scope_narrow_projection_and_invalid_or_expired_links(
    review,
    log_case,
    flag,
    call,
    demonstration_patient,
    lab,
    supervisor,
    clock,
    participant,
    patient,
    make_user,
    clinic,
):
    real = log_case(clinical_history="Synthetic private history.")
    demo = log_case(patient=demonstration_patient, demonstration=True)
    when = moment(4, 11, 11)
    for case in (real, demo):
        recorded = flag(case, when)
        entry = call(case, when, recorded)
        flag(case, when)
    current = tables(review)["findings"][0]
    assert [current[key]["count"] for key in COHORTS] == [2, 1, 1]
    # A case selector can narrow to no readable records even with a valid role.
    with patch.object(quality, "readable_cases", return_value=Case.objects.none()):
        empty = tables(review)["findings"][0]
        lists(review, empty, [], [])
        assert empty["median_hours"] is None
        assert review.get(current["all"]["url"]).context["page_obj"].paginator.count == 0
    seal(lab, supervisor)
    sealed = tables(review)["findings"][0]
    assert [sealed[key]["count"] for key in COHORTS] == [4, 2, 2]
    assert sealed["median_hours"] == Decimal("0.0")
    reads = AccessRecord.objects.count()
    for user in (
        supervisor,
        make_user("quality-log", "supervisor"),
        make_user("log-admin", "admin"),
    ):
        review.force_login(user)
        for key in COHORTS:
            # A previous link must re-read scope, regardless of partial rendering.
            with CaptureQueriesContext(connection) as queries:
                response = review.get(current[key]["url"], headers={"HX-Request": "true"})
            assert response.status_code == 200 and "no-store" in response["Cache-Control"]
            page = response.context["page_obj"]
            assert page.paginator.count == sealed[key]["count"]
            assert not page.paginator.object_list
            assert sum(row["demonstration"] for row in page) == len(page) // 2
            assert all(
                row.keys()
                == {
                    "case_pk",
                    "case_number",
                    "demonstration",
                    "sequence",
                    "recorded_at",
                    "first_call",
                    "flagged_text",
                    "first_call_text",
                }
                for row in page
            )
            for value in (
                participant.name,
                participant.phone,
                patient.family_name,
                patient.number,
                entry.message,
                real.clinical_history,
                recorded.description,
            ):
                assert value not in response.content.decode()
            sql = " ".join(query["sql"] for query in queries)
            for field in (
                "patient_id",
                "recipient_name",
                "message",
                "description",
                "speaker_name",
                "read_back",
                "clinical_history",
            ):
                assert f'"{field}"' not in sql
            # The demonstration seal uses the audit event's own timestamp.
            for query in queries:
                if "reports_callentry" in query["sql"]:
                    assert '"occurred_at"' not in query["sql"]
    assert AccessRecord.objects.count() == reads
    url = current["all"]["url"]
    for bad in (
        url.split("?")[0],
        url.replace("/all/", "/reason/"),
        url.replace("/all/", "/delayed/"),
        url.replace("/2024-04/", "/2024-03/"),
        url + "&at=",
        url + "&reason=1",
        url + "&days=10",
        url + "&ahead=yes",
        url + "&q=x&q=y",
        url + "&sort=call&sort=number",
        url + "&page=1&page=2",
    ):
        response = review.get(bad)
        assert response.status_code == 400 and b"List unavailable" in response.content
        assert real.number not in response.content.decode()
    clock(moment(5, 1, year=2025))
    assert review.get(url).status_code == 400
    supervisor.groups.clear()
    for user in (supervisor, make_user("log-portal", client=clinic)):
        review.force_login(user)
        for key in COHORTS:
            with CaptureQueriesContext(connection) as denied:
                response = review.get(current[key]["url"], headers={"HX-Request": "true"})
            assert response.status_code == 403
            assert all("reports_callentry" not in query["sql"] for query in denied)


def test_one_statement_for_months_and_constant_page_and_filtered_list_queries(
    review, supervisor, log_case, flag, call
):
    start = moment(4, 1)

    def add(index):
        case = log_case()
        first = flag(case, start)
        flag(case, start + TICK)
        call(case, start + (40 - index) * HOUR, first)
        call(case, start + 41 * HOUR, first)
        return case

    def counts(n):
        with CaptureQueriesContext(connection) as queries:
            current = tables(review)["findings"][0]
        costs = [len(queries)]
        # The separate consultation list check includes the effective call time
        # even when the reporting target and its timing table are absent.
        call_queries = [q["sql"] for q in queries if "reports_callentry" in q["sql"]]
        assert len(call_queries) == 2
        consultations = [sql for sql in call_queries if "intraoperative_receipt" in sql]
        assert len(consultations) == 1
        assert "BIT_XOR(" in consultations[0] and "COUNT(" in consultations[0]
        assert '"occurred_at"' in consultations[0]
        for column in ("patient_id", "recipient_name", "description", "message", "preliminary"):
            assert f'"{column}"' not in consultations[0]
        statements = [sql for sql in call_queries if "intraoperative_receipt" not in sql]
        assert len(statements) == 1 and "ROW_NUMBER()" in statements[0]
        for column in ("patient_id", "recipient_name", "description", "message", "occurred_at"):
            assert f'"{column}"' not in statements[0]
        for key in COHORTS:
            link = current[key]
            expected = 2 * n if key == "all" else n
            with CaptureQueriesContext(connection) as queries:
                first = records(review, link, expected)
            costs.append(len(queries))
            assert len(first) == min(expected, 25)
            if n == 40:
                ordered = []
                for number in range(1, first.paginator.num_pages + 1):
                    response = review.get(link["url"] + f"&sort=number&page={number}")
                    ordered.extend(response.context["page_obj"])
                    assert dict(parse_qsl(urlsplit(link["url"]).query)).keys() <= {
                        field.name for field in response.context["hidden"]
                    }
                assert len({(row["case_pk"], row["sequence"]) for row in ordered}) == expected
                numbers = [row["case_number"] for row in ordered]
                assert numbers == sorted(numbers)
        return costs

    case = add(0)
    review.get(PAGE)
    one = counts(1)
    more = [add(index) for index in range(1, 40)]
    assert counts(40) == one
    current = tables(review)["findings"][0]
    assert current["median_hours"] == Decimal("20.5")
    url = current["communicated"]["url"]
    for sort, expected in (("call", more[-1]), ("-call", case), ("-number", more[-1])):
        assert review.get(url + f"&sort={sort}").context["page_obj"][0]["case_pk"] == expected.pk
    search = review.get(current["all"]["url"] + f"&q={case.number}&sort=flagged")
    assert [row["sequence"] for row in search.context["page_obj"]] == [1, 2]
    assert reverse("cases:detail", args=[case.pk]) in search.content.decode()
    assert b"No flags match these filters" in review.get(url + "&q=ABSENT").content
    assert review.get(url + "&q=" + "x" * 201).context["page_obj"].paginator.count == 0
    scope = quality.reading(supervisor, moment(4, 11, 12))
    with CaptureQueriesContext(connection) as queries:
        assert len(quality.finding_counts(scope)) == 13
    assert len(queries) == 1
