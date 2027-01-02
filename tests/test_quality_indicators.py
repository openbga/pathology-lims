"""Monthly figures, exact period boundaries and the rows each count opens."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from html import escape
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qsl, quote, urlsplit

import pytest
from django.core.cache import cache
from django.db import DatabaseError, connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.roles import ROLES
from cases.corrections import CASE_COLUMNS
from cases.days import day_start, laboratory_date, laboratory_zone
from cases.models import Case
from cases.tests.issued import cancel_case, correct_case
from catalog.models import Priority
from catalog.services import (
    create_amendment_category,
    create_reason,
    update_amendment_category,
    update_reason,
)
from core import lab_profile, quality
from core.models import AccessRecord
from histology.microtomy import cut_again
from histology.models import Block
from histology.tests.helpers import accession_case
from histology.tests.test_rejected_slides import check, cut, reject, seal
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import sign
from requisitions.models import Deficiency
from requisitions.tests.conftest import *  # noqa: F403 - synthetic case workflow fixtures
from requisitions.tests.helpers import contact, decided, gross, oral, raised
from signout.diagnosis import save_diagnosis
from signout.services import assign_case

pytestmark = pytest.mark.django_db
PAGE = reverse("quality-indicators")
DASHBOARD = reverse("dashboard")
TICK = timedelta(microseconds=1)


def moment(month, day, hour=0, minute=0, *, year=2024):
    return datetime(year, month, day, hour, minute, tzinfo=laboratory_zone()).astimezone(UTC)


@pytest.fixture(autouse=True)
def laboratory(settings):
    settings.TIME_ZONE = "America/New_York"


@pytest.fixture
def clock(monkeypatch):
    """Pin just the two read paths. Sessions and audit clocks keep their real time."""

    def pin(now):
        reading = SimpleNamespace(
            now=lambda: now, localtime=timezone.localtime, override=timezone.override
        )
        monkeypatch.setattr("core.quality_views.timezone", reading)
        monkeypatch.setattr("core.views.timezone", reading)

    pin(moment(4, 11, 12))
    return pin


@pytest.fixture
def receive(accessioner, accession_args):
    def make(at, created=None, **changes):
        with patch.object(
            Case._meta.get_field("created_at"), "get_default", return_value=created or at
        ):
            return accession_case(
                actor=accessioner,
                **accession_args(
                    received_at=at, **{"collected_on": laboratory_date(at), **changes}
                ),
            )

    return make


@pytest.fixture
def review(client, supervisor, lab, clock):
    lab.case_delay_days = 10
    lab.save(update_fields=["case_delay_days"])
    client.force_login(supervisor)
    return client


def tables(client):
    response = client.get(PAGE)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    output = response.context["tables"]
    assert not any(item.get("failed") for item in output)
    assert all(len(item["rows"]) == 13 for item in output)
    return {table["key"]: table["rows"] for table in output}


def records(client, link, count):
    assert link["count"] == count
    response = client.get(link["url"])
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    rows = response.context["page_obj"]
    assert rows.paginator.count == count
    if not count:
        assert b"No records in this count" in response.content
    return rows


def stage(client, name="accessioned"):
    result = client.get(DASHBOARD, {"role": "supervisor"})
    table = next(f for f in result.context["figures"] if f["key"] == "work_by_stage")
    return next(row for row in table["rows"] if row["code"] == name)


def test_calendar_bounds_use_the_lab_zone_and_first_valid_instant(settings):
    now = datetime(2025, 1, 1, 2, tzinfo=UTC)
    with timezone.override("Pacific/Kiritimati"):
        periods = quality.months(now)
        assert len(periods) == 13 and periods[0].end == now
        assert [period.key for period in periods[::6]] == ["2024-12", "2024-06", "2023-12"]
        assert periods[10].day == date(2024, 2, 29)
        assert periods[9].end - periods[9].start == timedelta(days=31, hours=-1)
        assert periods[1].end - periods[1].start == timedelta(days=30, hours=1)
        assert all(a.start == b.end for a, b in zip(periods[:-1], periods[1:], strict=True))
    for zone, day, expected in (
        ("America/Havana", date(2020, 11, 1), datetime(2020, 11, 1, 4, tzinfo=UTC)),
        ("America/Asuncion", date(2017, 10, 1), datetime(2017, 10, 1, 4, tzinfo=UTC)),
        ("Pacific/Apia", date(2011, 12, 30), datetime(2011, 12, 30, 10, tzinfo=UTC)),
    ):
        settings.TIME_ZONE = zone
        assert day_start(day) == expected
        assert laboratory_date(expected - TICK) < day <= laboratory_date(expected)
    settings.TIME_ZONE = "Pacific/Kiritimati"
    assert quality.months(moment(1, 15, year=1995))[1].day == date(1994, 12, 30)
    assert quality.per_hundred(1, 16) == Decimal("6.3")
    assert quality.per_thousand(1, 32) == Decimal("31.3")


def test_prior_arrears_back_entry_cutoffs_correction_and_cancellation(
    review, supervisor, receive, clock
):
    close = moment(4, 1)
    old = receive(moment(1, 1, year=2022))
    late = receive(moment(3, 21) - TICK)
    on_limit = receive(moment(3, 21))
    back_entered = receive(moment(3, 18), created=close)
    first = receive(close)
    today = receive(moment(4, 11, 12))
    with timezone.override("Asia/Tokyo"):
        result = tables(review)
        current, previous = result["open"][:2]
        assert records(review, result["open"][-1]["all"], 1)[0]["case_pk"] == old.pk
        assert [row["case_pk"] for row in records(review, previous["all"], 3)] == [
            old.pk,
            late.pk,
            on_limit.pk,
        ]
        assert records(review, previous["delayed"], 2)[1]["age"] == 11
        assert records(review, previous["all"], 3)[2]["age"] == 10
        assert records(review, current["all"], 5)[-1]["case_pk"] == first.pk
        assert records(review, current["delayed"], 4)[1]["case_pk"] == back_entered.pk
        assert {
            r["case_pk"] for r in records(review, result["deficiencies"][1]["receipts"], 3)
        } == {
            late.pk,
            on_limit.pk,
            back_entered.pk,
        }
        records(review, result["deficiencies"][0]["receipts"], 1)
    clock(today.received_at + TICK)
    assert records(review, tables(review)["open"][0]["all"], 6)[-1]["case_pk"] == today.pk
    # The link keeps the earlier calculation instant even after the clock advances.
    records(review, current["all"], 5)
    details = {key: getattr(late, column) for column, key in CASE_COLUMNS.items()}
    details["received_at"] = moment(3, 22)
    correct_case(actor=supervisor, case_id=late.pk, reason="Corrected receipt.", **details)
    cancel_case(actor=supervisor, case_id=old.pk, reason="Withdrawn later.")
    updated = tables(review)
    records(review, updated["open"][1]["all"], 2)
    records(review, updated["open"][1]["delayed"], 0)
    records(review, updated["open"][-1]["all"], 0)
    assert review.get(previous["all"]["url"]).context["page_obj"].paginator.count == 2


def test_originals_only_by_signing_month_and_historical_open_status(
    review, supervisor, receive, assistant, signer, renderer, clock, reason, accessioner
):
    def signed(receipt, at):
        case = receive(receipt)
        part = case.parts.get()
        gross(assistant, part)
        assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
        with patch("signout.diagnosis._database_clock", return_value=at - TICK):
            save_diagnosis(
                actor=signer, case_id=case.pk, parts=[part.pk], text="Synthetic finding."
            )
        with patch.object(
            Deficiency._meta.get_field("raised_at"), "get_default", return_value=receipt
        ):
            raised(accessioner, case, reason, holding=False)
        with patch("reports.services._database_clock", return_value=at):
            sign(signer, case)
        return case

    close = moment(4, 1)
    at_close = signed(moment(3, 22), close)
    later = signed(moment(3, 23) - TICK, moment(4, 2))
    earlier = signed(moment(2, 28), close - TICK)
    with timezone.override("Pacific/Honolulu"):
        clock(close)
        current, previous = tables(review)["signed"][:2]
        records(review, current["all"], 0)
        assert records(review, previous["delayed"], 1)[0]["case_pk"] == earlier.pk
        clock(moment(4, 5))
        result = tables(review)
        current, previous = result["signed"][:2]
        assert current["rate"] == Decimal("50.0")
        rows = records(review, current["all"], 2)
        assert [(r["case_pk"], r["age"]) for r in rows] == [(later.pk, 11), (at_close.pk, 10)]
        assert records(review, current["delayed"], 1)[0]["case_pk"] == later.pk
        records(review, previous["all"], 1)
        assert {r["case_pk"] for r in records(review, result["open"][1]["all"], 2)} == {
            at_close.pk,
            later.pk,
        }
        records(review, result["open"][0]["all"], 0)
        records(review, result["deficiencies"][1]["all"], 2)


def test_independent_receipt_and_issue_cohorts_and_frozen_wording(
    review, supervisor, accessioner, reason, receive, participant
):
    old = receive(moment(2, 29))
    recent = receive(moment(4, 1))
    other = create_reason(actor=supervisor, code="EXNOTE", name="Missing instructions")
    field = Deficiency._meta.get_field("raised_at")
    with patch.object(field, "get_default", return_value=moment(4, 1) - TICK):
        accepted = raised(accessioner, old, reason)
        decided(accessioner, accepted)
    with patch.object(field, "get_default", return_value=moment(4, 1)):
        first = raised(accessioner, old, reason, holding=False)
        contact(accessioner, first, participant)
        raised(accessioner, recent, reason, recent.parts.get())
        raised(accessioner, recent, other, holding=False)
        oral(accessioner, recent)
    update_reason(
        actor=supervisor,
        reason_id=reason.pk,
        expected_revision=reason.revision,
        name="Damaged container",
        is_active=False,
        reason="Revised catalogue.",
    )
    current, previous = tables(review)["deficiencies"][:2]
    records(review, previous["receipts"], 0)
    assert previous["reasons"][0]["rate"] is None
    records(review, previous["reasons"][0]["issues"], 1)
    records(review, current["receipts"], 1)
    records(review, current["all"], 3)
    assert [(r["code"], r["rate"]) for r in current["reasons"]] == [
        ("EXNOTE", Decimal("100.0")),
        ("LEAK", Decimal("200.0")),
    ]
    leak = current["reasons"][1]
    assert leak["name"] == "Damaged container"
    issues = records(review, leak["issues"], 2)
    assert [row["part__designator"] for row in issues] == [None, "A"]
    assert all(row["reason_name"] == reason.name for row in issues)
    assert first.note not in review.get(leak["issues"]["url"]).content.decode()


def test_slide_identity_not_events_and_only_qualifying_times(
    review, histotechnologist, case, grossed, he, parts
):
    block = Block.objects.filter(part=parts[0]).first()
    actor = histotechnologist
    first, second, third = cut(actor, case, block, count=3)
    unstained = cut(actor, case, block, kind="unstained")[0]
    start = moment(4, 1)
    check(actor, case, first, start - TICK)
    reject(actor, case, first, start)
    check(actor, case, second, start)
    reject(actor, case, second, start + TICK, to_cut_again=True)
    reject(actor, case, unstained, start)
    check(actor, case, third, moment(4, 11, 12))
    cut_again(actor=actor, case_id=case.pk, slide_id=second.pk, first=5, stain=he.pk)
    recut = second.replacement
    result = tables(review)["slides"]
    assert records(review, result[1]["all"], 1)[0]["rejected"] is None
    records(review, result[1]["rejected"], 0)
    assert result[2]["rate"] is None
    rows = records(review, result[0]["all"], 2)
    assert rows[1]["checked"] is None and rows[0]["checked"] == start
    records(review, result[0]["rejected"], 2)
    check(actor, case, recut, start + timedelta(hours=1))
    updated = tables(review)["slides"][0]
    assert updated["rate"] == Decimal("66.7")
    assert {row["slide"] for row in records(review, updated["all"], 3)} == {
        "A1-1",
        "A1-2",
        "A1-5",
    }
    assert b"Folded section" not in review.get(updated["all"]["url"]).content


def test_all_counts_match_lists_inside_and_outside_the_demonstration(
    review,
    lab,
    supervisor,
    receive,
    demonstration_patient,
    accessioner,
    reason,
    punch,
    formalin,
    assistant,
    histotechnologist,
    he,
):
    # Both kinds of case have a rejected part, a second part with a rejected slide
    # and a receipt in March. Events on the two parts occur in April.
    for options in ({}, {"patient": demonstration_patient, "demonstration": True}):
        case = receive(
            moment(3, 1),
            parts=[
                {"site_text": side, "procedure": punch, "fixative": formalin}
                for side in ("Left", "Right")
            ],
            **options,
        )
        first, second = case.parts.order_by("sequence")
        with patch.object(
            Deficiency._meta.get_field("raised_at"), "get_default", return_value=moment(4, 1)
        ):
            issue = raised(accessioner, case, reason, first)
            decided(accessioner, issue, "reject")
        gross(assistant, second, ["Synthetic block"])
        slide = cut(histotechnologist, case, Block.objects.get(part=second))[0]
        reject(histotechnologist, case, slide, moment(4, 2))

    for expected in (1, 2):
        if expected == 2:
            seal(lab, supervisor)
        series = tables(review)
        assert series["open"][0]["delayed"]["count"] == expected
        assert series["deficiencies"][1]["receipts"]["count"] == expected
        assert series["deficiencies"][0]["reasons"][0]["issues"]["count"] == expected
        assert series["slides"][0]["rejected"]["count"] == expected
        for rows in series.values():
            for row in rows:
                links = [link for link in row.values() if isinstance(link, dict)]
                links.extend(entry["issues"] for entry in row.get("reasons", []))
                for link in links:
                    page = records(review, link, link["count"])
                    if link["count"]:
                        assert sum(r["demonstration"] for r in page) == expected - 1


def test_stage_current_priority_held_demonstration_and_setting_changes(
    review, receive, accessioner, reason, lab, make_user, demonstration_patient, supervisor
):
    admin = make_user("review-admin", "admin")
    urgent = Priority.objects.create(code="RUSH", name="Rush", position=1)
    boundary = moment(4, 1)
    limited = receive(boundary, priority=urgent)
    oldest = receive(moment(3, 1), priority=urgent)
    receive(boundary - TICK, patient=demonstration_patient, demonstration=True)
    raised(accessioner, oldest, reason)
    info = stage(review)
    assert (info["count"], info["ahead"], info["oldest"]) == (3, 2, oldest.received_at)
    assert (info["delayed"], info["delayed_ahead"], info["delayed_oldest"]) == (
        2,
        1,
        oldest.received_at,
    )
    assert info["delayed_demo"] == info["demonstration"] == 1
    assert "received_before=2024-04-01" in info["delayed_url"]
    delayed = review.get(info["delayed_url"])
    assert delayed.context["page_obj"].paginator.count == 2
    assert limited.number not in delayed.content.decode()
    assert "Demonstration" in delayed.content.decode()
    ahead = review.get(info["delayed_url"] + "&ahead=yes")
    assert [r["case_pk"] for r in ahead.context["page_obj"]] == [oldest.pk]
    assert (
        review.get(info["delayed_url"] + "&ahead=invalid").context["page_obj"].paginator.count == 0
    )
    first = tables(review)
    records(review, first["open"][0]["delayed"], 1)
    records(review, first["open"][1]["all"], 1)
    seal(lab, supervisor)
    sealed = tables(review)
    records(review, sealed["open"][0]["delayed"], 2)
    records(review, sealed["open"][1]["all"], 2)
    old = sealed["open"][1]["delayed"]["url"]
    lab_profile.save_case_delay(actor=admin, days=60, reason="Set a longer period.")
    records(review, tables(review)["open"][1]["delayed"], 0)
    assert stage(review)["delayed"] == 0
    assert review.get(old).status_code == 409 and review.get(info["delayed_url"]).status_code == 409
    lab_profile.save_case_delay(actor=admin, days=None, reason="No limit.")
    assert set(tables(review)) == {
        "amendments",
        "deficiencies",
        "findings",
        "slides",
        "second-reviews",
        "intraoperative-outcomes",
    }
    assert "delayed" not in stage(review)
    shown = review.get(DASHBOARD).content.split(b'data-figure="work_by_stage"')[1]
    assert b"Delayed cases" not in shown.split(b"</table>")[0]
    for url in (old, info["delayed_url"]):
        refused = review.get(url)
        assert refused.status_code == 409 and b"List unavailable" in refused.content
        assert oldest.number not in refused.content.decode()


def test_every_link_rechecks_account_and_projections_even_for_partial_requests(
    review, make_user, clinic, patient, supervisor, receive, accessioner, reason
):
    case = receive(moment(3, 1), clinical_history="Private description.")
    with patch.object(
        Deficiency._meta.get_field("raised_at"), "get_default", return_value=moment(4, 1)
    ):
        issue = raised(accessioner, case, reason)
    series = tables(review)
    links = [
        PAGE,
        series["open"][0]["delayed"]["url"],
        series["deficiencies"][0]["reasons"][0]["issues"]["url"],
        stage(review)["delayed_url"],
    ]
    finding_links = [
        series["findings"][0][cohort]["url"] for cohort in ("all", "communicated", "outstanding")
    ]
    reads = AccessRecord.objects.count()
    for user in (
        supervisor,
        make_user("quality-admin", "admin"),
        make_user("plain-supervisor", "supervisor"),
    ):
        review.force_login(user)
        for url in [*links, *finding_links]:
            response = review.get(url, headers={"HX-Request": "true"})
            assert response.status_code == 200 and "no-store" in response["Cache-Control"]
            for text in (patient.number, patient.family_name, case.clinical_history, issue.note):
                assert text not in response.content.decode()
            if url in finding_links:
                assert response.context["page_obj"].paginator.count == 0
            elif url != PAGE:
                rows = response.context["page_obj"]
                assert rows.paginator.count == 1 and rows[0]["case_number"] == case.number
                assert not rows.paginator.object_list
                assert not {"patient", "patient_id", "note", "clinical_history"} & rows[0].keys()
    assert AccessRecord.objects.count() == reads
    links.extend(finding_links)
    supervisor.groups.clear()
    denied = [
        supervisor,
        make_user("quality-portal", client=clinic),
        make_user("quality-elevated", is_staff=True, is_superuser=True),
        *(
            make_user(f"quality-{role}", role, grant=True)
            for role in ROLES
            if role not in {"admin", "supervisor"}
        ),
    ]
    for user in denied:
        review.force_login(user)
        for url in links:
            for headers in ({}, {"HX-Request": "true"}):
                refused = review.get(url, headers=headers)
                assert refused.status_code == 403 and "no-store" in refused["Cache-Control"]
                assert case.number not in refused.content.decode()
    inactive = make_user("quality-inactive", "supervisor", is_active=False)
    review.force_login(inactive)
    assert all(review.get(url).status_code in (302, 403) for url in links)
    review.logout()
    assert all(review.get(url).status_code == 302 for url in links)


def test_invalid_combinations_never_broaden_the_list(review, receive, clock):
    case = receive(moment(3, 3))
    link = tables(review)["open"][0]["all"]["url"]
    at = quote(dict(parse_qsl(urlsplit(link).query))["at"])
    bad = [
        link.replace("/open/", "/other/"),
        link.replace("/all/", "/rejected/"),
        link.replace("/2024-04/", "/2023-03/"),
        link.replace(at, "2024-05-01T00:00:00Z"),
        link.replace(at, "2024-03-31T00:00:00Z"),
        link.replace(at, "malformedZ"),
        link.replace(at, "2024-04-02"),
        link + "&reason=1",
        link + "&days=10",
        link.split("?")[0],
        stage(review)["delayed_url"].replace("accessioned", "cancelled"),
        stage(review)["delayed_url"].replace("accessioned", "nonexistent"),
        *(
            reverse(
                "quality-records",
                args=["2024-03", "deficiencies", "reason"],
                query={"reason": reason},
            )
            for reason in ("x", "0", "123456789", "9" * 19, "9" * 4500)
        ),
    ]
    for url in bad:
        response = review.get(url)
        assert response.status_code == 400 and case.number not in response.content.decode()
        assert PAGE in response.content.decode() and "no-store" in response["Cache-Control"]
    clock(moment(5, 1))
    assert review.get(link).context["month"].day == date(2024, 4, 11)


def test_savepoint_isolates_indicator_failure(review, caplog):
    def broken(scope):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")

    with patch.object(quality, "slide_counts", side_effect=broken):
        response = review.get(PAGE)
    assert response.status_code == 200 and b"Not calculated" in response.content
    assert [t["key"] for t in response.context["tables"] if t.get("failed")] == ["slides"]
    with patch.object(quality, "open_counts", side_effect=DatabaseError("Private detail")):
        response = review.get(PAGE)
    assert len(response.context["tables"][-1]["rows"]) == 13
    assert "figure=open error=DatabaseError" in caplog.text and "Private detail" not in caplog.text
    with patch.object(quality, "amendment_counts", side_effect=broken):
        response = review.get(PAGE)
    assert [t["key"] for t in response.context["tables"] if t.get("failed")] == ["amendments"]
    with patch.object(quality, "finding_counts", side_effect=broken):
        response = review.get(PAGE)
    assert [t["key"] for t in response.context["tables"] if t.get("failed")] == ["findings"]
    assert b"This indicator could not be calculated" in response.content
    assert b"Amended reports signed" in response.content


def test_one_statement_each_and_constant_page_and_list_queries(
    review, supervisor, reason, accessioner, receive, clock
):
    clock(moment(4, 30))
    other = create_reason(actor=supervisor, code="OTHER", name="Packaging")

    def add(extra=False):
        case = receive(moment(4, 1))
        with patch.object(
            Deficiency._meta.get_field("raised_at"), "get_default", return_value=moment(4, 2)
        ):
            raised(accessioner, case, reason, holding=False)
            if extra:
                raised(accessioner, case, other, holding=False)

    def costs(count):
        totals = {}
        with CaptureQueriesContext(connection) as queries:
            series = tables(review)
        totals["page"] = len(queries)
        with CaptureQueriesContext(connection) as queries:
            live = stage(review)
        totals["dashboard"] = len(queries)
        assert live["delayed"] == count
        listed = series["deficiencies"][0]
        assert len(listed["reasons"]) == (1 if count == 1 else 2)
        for name, link in (
            ("issues", listed["reasons"][0]["issues"]),
            ("receipts", listed["receipts"]),
            ("backlog", series["open"][0]["delayed"]),
            ("stage", {"count": live["delayed"], "url": live["delayed_url"]}),
        ):
            with CaptureQueriesContext(connection) as queries:
                first = records(review, link, count)
            totals[name] = len(queries)
            assert len(first) == min(25, count)
            if count > 25:
                chosen = review.get(link["url"] + "&sort=number")
                assert (
                    escape(reverse("cases:detail", args=[first[0]["case_pk"]]))
                    in chosen.content.decode()
                )
                more = review.get(link["url"] + "&page=2")
                second = more.context["page_obj"]
                assert second.paginator.count == count and len(second) == count - 25
                assert len({r["case_pk"] for r in [*first, *second]}) == count
                assert set(dict(parse_qsl(urlsplit(link["url"]).query))) <= {
                    f.name for f in more.context["hidden"]
                }
        return totals

    add()
    stage(review)  # save the role choice before measuring
    one = costs(1)
    for _ in range(39):
        add(extra=True)
    assert costs(40) == one
    scope = quality.reading(supervisor, moment(4, 30))
    for aggregate in (
        quality.signed_counts,
        quality.open_counts,
        quality.deficiency_counts,
        quality.slide_counts,
        quality.amendment_counts,
        quality.finding_counts,
        quality.reply_counts,
    ):
        with CaptureQueriesContext(connection) as queries:
            assert len(aggregate(scope)) == 13
        assert len(queries) == 1 and "COUNT(" in queries[0]["sql"]


@pytest.fixture
def issue_report(receive, assistant, supervisor, signer, synthetic_pdf):
    def issue(receipt, at, by=signer, **options):
        case = receive(receipt, **options)
        part = case.parts.get()
        gross(assistant, part)
        assign_case(actor=supervisor, case_id=case.pk, pathologist=by.pk, seen=None)
        with patch("signout.diagnosis._database_clock", return_value=at - TICK):
            save_diagnosis(actor=by, case_id=case.pk, parts=[part.pk], text="Synthetic finding.")
        with patch("reports.services._database_clock", return_value=at):
            return case, sign(by, case)

    return issue


def revise(signer, case, target, category, at, site):
    with patch("reports.services._database_clock", return_value=at):
        return amendment(signer, case, target, category=category, values=(("site:A", site),))


def test_amendments_use_local_signing_month_and_keep_all_versions_and_frozen_words(
    review, lab, clock, issue_report, signer, supervisor
):
    lab.case_delay_days = None
    lab.save(update_fields=["case_delay_days"])
    category = create_amendment_category(
        actor=supervisor, code="SITE", name="Specimen description corrected"
    )
    current_cutoff = moment(4, 11, 12)
    case, original = issue_report(moment(2, 20), moment(3, 1) - TICK)
    march = revise(signer, case, original, category, moment(3, 1), "Synthetic site one")
    with patch("reports.services._database_clock", return_value=moment(3, 10, 3)):
        addendum(signer, case, march)
    category = update_amendment_category(
        actor=supervisor,
        category_id=category.pk,
        expected_revision=category.revision,
        name="Specimen site corrected",
        reason="Clarify the demo wording.",
    )
    april = revise(signer, case, march, category, moment(4, 1), "Synthetic site two")
    boundary = revise(signer, case, april, category, current_cutoff, "Synthetic site three")
    _, comparator = issue_report(moment(3, 2), moment(4, 1, 1))
    update_amendment_category(
        actor=supervisor,
        category_id=category.pk,
        expected_revision=category.revision,
        is_active=False,
        reason="Retire the example choice.",
    )

    with timezone.override("Asia/Tokyo"):
        current, previous, february = tables(review)["amendments"][:3]
    assert current["reasons"][0]["rate"] == Decimal("1000.0")
    assert previous["reasons"][0]["rate"] is None
    assert previous["reasons"][0]["name"] == "Specimen site corrected"
    march_reason = previous["reasons"][0]["issues"]
    march_list = records(review, march_reason, 1)
    assert march_list[0]["version_number"] == march.number
    assert march_list[0]["reason_name"] == "Specimen description corrected"
    records(review, previous["originals"], 0)
    records(review, previous["all"], 1)
    assert records(review, february["originals"], 1)[0]["version_number"] == original.number
    records(review, february["all"], 0)
    assert records(review, current["all"], 1)[0]["version_number"] == april.number
    assert records(review, current["originals"], 1)[0]["version_number"] == comparator.number
    assert records(review, current["reasons"][0]["issues"], 1)[0]["reason_code"] == category.code
    assert all("days=" not in current[key]["url"] for key in ("originals", "all"))

    clock(current_cutoff + TICK)
    increased = tables(review)["amendments"][0]
    assert increased["reasons"][0]["rate"] == Decimal("2000.0")
    assert [
        row["version_number"] for row in records(review, increased["reasons"][0]["issues"], 2)
    ] == [boundary.number, april.number]
    records(review, increased["all"], 2)
    records(review, current["all"], 1)
    for version, link in ((april, increased["all"]), (comparator, increased["originals"])):
        response = review.get(link["url"])
        assert (
            reverse("reports:version", kwargs={"number": version.number})
            in response.content.decode()
        )
    clock(moment(5, 1))
    records(review, current["all"], 1)  # the captured April cutoff survives the month change


def test_amendment_links_recheck_scope_and_expose_only_version_facts(
    review, lab, issue_report, signer, demonstration_patient, supervisor, make_user, clinic
):
    rush = Priority.objects.create(code="URGENT", name="Urgent", position=1)
    category = create_amendment_category(actor=supervisor, code="DETAIL", name="Detail corrected")
    regular, regular_first = issue_report(
        moment(4, 1), moment(4, 2), clinical_history="Private synthetic history."
    )
    demo, demo_first = issue_report(
        moment(4, 1),
        moment(4, 2, 1),
        patient=demonstration_patient,
        demonstration=True,
        priority=rush,
    )
    regular_version = revise(signer, regular, regular_first, category, moment(4, 3), "Example one")
    category = update_amendment_category(
        actor=supervisor,
        category_id=category.pk,
        expected_revision=category.revision,
        reason="Refine the example wording.",
        name="Accession detail corrected",
    )
    demo_version = revise(signer, demo, demo_first, category, moment(4, 3, 1), "Example two")
    current = tables(review)["amendments"][0]
    links = [current["all"], current["originals"], current["reasons"][0]["issues"]]
    reads = AccessRecord.objects.count()
    for link in links:
        records(review, link, 1)
    seal(lab, supervisor)
    for link in links:
        assert review.get(link["url"]).context["page_obj"].paginator.count == 2
    updated = tables(review)["amendments"][0]
    assert updated["reasons"][0]["rate"] == Decimal("1000.0")
    assert {row["version_number"] for row in records(review, updated["all"], 2)} == {
        demo_version.number,
        regular_version.number,
    }
    assert sum(row["demonstration"] for row in records(review, updated["originals"], 2)) == 1
    listed = updated["reasons"][0]["issues"]
    with CaptureQueriesContext(connection) as queries:
        response = review.get(listed["url"], headers={"HX-Request": "true"})
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert len(response.context["page_obj"]) == 2
    assert not response.context["page_obj"].paginator.object_list
    assert all(
        row.keys()
        == {
            "signed_at",
            "reason_code",
            "reason_name",
            "case_pk",
            "case_number",
            "demonstration",
            "version_number",
        }
        for row in response.context["page_obj"]
    )
    assert (
        b"Private synthetic history" not in response.content
        and b"Synthetic finding" not in response.content
    )
    sql = " ".join(query["sql"] for query in queries)
    for field in (
        '"content"',
        '"amendment_values"',
        '"patient_id"',
        '"clinical_history"',
        '"reason"',
    ):
        assert field not in sql
    assert AccessRecord.objects.count() == reads

    url = updated["all"]["url"]
    matches = review.get(url + f"&q={regular_version.number}").context["page_obj"]
    assert [r["version_number"] for r in matches] == [regular_version.number]
    missing = review.get(url + "&q=EXAMPLE-NOT-RECORDED")
    assert missing.context["page_obj"].paginator.count == 0
    assert missing.context["active_filters"][0]["label"] == "Search"
    assert b"No reports match these filters" in missing.content
    for link, orders in (
        (
            listed,
            {
                "version": (regular_version.number, demo_version.number),
                "number": (regular_version.number, demo_version.number),
                "signed": (regular_version.number, demo_version.number),
                "reason": (demo_version.number, regular_version.number),
            },
        ),
        (
            updated["originals"],
            {
                sort: (regular_first.number, demo_first.number)
                for sort in ("version", "number", "signed")
            },
        ),
    ):
        for sort, expected in orders.items():
            for prefix, ordered in (("", expected), ("-", expected[::-1])):
                rows = review.get(link["url"] + f"&sort={prefix}{sort}").context["page_obj"]
                assert tuple(row["version_number"] for row in rows) == ordered
    invalid = (
        url + "&ahead=yes",
        url + "&days=10",
        url + "&reason=1",
        listed["url"] + "&reason=1",
        listed["url"].replace(f"reason={category.pk}", "reason=999999"),
        listed["url"].split("&reason=")[0],
    )
    for target in invalid:
        refused = review.get(target)
        assert refused.status_code == 400 and b"List unavailable" in refused.content
    admin = make_user("amendment-quality-admin", "admin")
    review.force_login(admin)
    records(review, listed, 2)
    supervisor.groups.clear()
    for reader in (supervisor, make_user("amendment-quality-portal", client=clinic), signer):
        review.force_login(reader)
        for target in (PAGE, *(link["url"] for link in links)):
            assert review.get(target, headers={"HX-Request": "true"}).status_code == 403


def test_amendment_queries_stay_constant_with_grouped_reasons_and_pagination(
    review, issue_report, signer, supervisor
):
    first = create_amendment_category(actor=supervisor, code="DETAIL", name="Detail corrected")
    other = create_amendment_category(actor=supervisor, code="SITE", name="Site corrected")

    def add(category):
        cache.clear()  # Each two-signature fixture gets a new confirmation window.
        case, original = issue_report(moment(4, 1), moment(4, 2))
        revise(signer, case, original, category, moment(4, 3), "Example location")

    def costs(count):
        with CaptureQueriesContext(connection) as page_queries:
            current = tables(review)["amendments"][0]
        costs = [len(page_queries)]
        amendment_sql = [
            query["sql"]
            for query in page_queries
            if 'FROM "reports_amendmentcategory"' in query["sql"]
            or 'JOIN "reports_amendmentcategory"' in query["sql"]
        ]
        assert len(amendment_sql) == 1 and "UNION ALL" in amendment_sql[0]
        for column in ('"content"', '"amendment_values"', '"patient_id"'):
            assert column not in amendment_sql[0]
        assert len(current["reasons"]) == (1 if count == 1 else 2)
        for link, expected in [
            (current["all"], count),
            (current["originals"], count),
            (current["reasons"][0]["issues"], min(count, 39)),
        ]:
            with CaptureQueriesContext(connection) as list_queries:
                first_page = records(review, link, expected)
            costs.append(len(list_queries))
            assert len(first_page) == min(25, expected)
            if expected > 25:
                response = review.get(link["url"] + "&page=2")
                second_page = response.context["page_obj"]
                assert second_page.paginator.count == expected
                assert len({r["version_number"] for r in [*first_page, *second_page]}) == expected
                assert dict(parse_qsl(urlsplit(link["url"]).query)).keys() <= {
                    f.name for f in response.context["hidden"]
                }
        return costs

    add(first)
    review.get(PAGE)  # Finish the signed-in session's initial page bookkeeping before measuring.
    one = costs(1)
    add(other)
    for _ in range(38):
        add(first)
    assert costs(40) == one
