"""Portal work counts use the same authorized rows as their linked lists."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection, reset_queries
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases import days
from cases.tests import issued
from catalog.models import Priority
from catalog.services import create_reason, update_reason
from clients import portal_work
from clients.models import ClientContact, ClientSite, PortalAccess
from clients.portal_cases import (
    ADDENDUM_OR_AMENDED,
    IN_PROGRESS,
    ON_HOLD,
    UNOPENED,
    report_window_start,
    unopened_reports,
)
from clients.tests import test_portal_cases as portal_cases
from clients.tests.test_portal_cases import detail, pdf
from core.models import AccessCapacity, AccessKind, AccessRecord
from histology.tests.helpers import accession_case
from jobs.models import Notice
from patients.services import create_patient
from reports.models import ReportVersion
from reports.tests.conftest import *  # noqa: F403 - issue real signed reports with these fixtures
from reports.tests.conftest import IDENTIFIER_VALUE, grant_sign_out, sign
from requisitions.tests.helpers import contact, decided, raised
from signout.diagnosis import save_diagnosis
from signout.services import assign_case
from signout.tests.conftest import gross_all

pytestmark = pytest.mark.django_db
portal = portal_cases.portal
reader = portal_cases.reader
signed = portal_cases.signed


def home(portal):
    response = portal.get(reverse("portal:home"))
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    return response


def sections(response):
    return {section["key"]: section for section in response.context["work"]["sections"]}


def figures(response):
    return {
        figure["key"]: figure
        for section in sections(response).values()
        for figure in section["figures"]
    }


@pytest.fixture
def hold_reason(supervisor):
    return create_reason(actor=supervisor, code="NEEDS_LABEL", name="Missing specimen label")


def linked(portal, figure):
    response = portal.get(figure["url"])
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    rows = response.context["page_obj"]
    assert rows.paginator.count == figure["count"]
    return list(rows)


def second_report(case, accessioner, supervisor, signer):
    gross_all(accessioner, case)
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer, seen=None)
    save_diagnosis(
        actor=signer,
        case_id=case.pk,
        parts=list(case.parts.values_list("pk", flat=True)),
        text="Synthetic example diagnosis.",
    )
    return sign(signer, case)


@pytest.mark.parametrize("on_hold", [False, True], ids=["received", "held"])
def test_figures_link_to_their_exact_rows_with_age_priority_and_demo(
    portal,
    reader,
    signed,
    drafted,
    supervisor,
    accessioner,
    accession_args,
    other_clinic,
    received,
    hold_reason,
    on_hold,
):
    urgent = Priority.objects.create(code="RUSH", name="Rush", position=1)
    progress_case = accession_case(
        actor=accessioner, **accession_args(demonstration=True, priority=urgent)
    )
    hold = raised(accessioner, progress_case, hold_reason) if on_hold else None
    cancelled = accession_case(actor=accessioner, **accession_args())
    issued.cancel_case(actor=supervisor, case_id=cancelled.pk, reason="Withdrawn request.")
    accession_case(actor=accessioner, **accession_args(client=other_clinic))

    response = home(portal)
    body = response.content
    assert (
        body.index(b"portal-work-heading")
        < body.index(b"portal-at-risk-heading")
        < body.index(b"portal-organization-heading")
    )
    assert b"Calculated" in body
    assert b"1 ahead of Routine" in body and b"1 demonstration record" in body
    assert (b"Contact the laboratory about cases on hold." in body) is on_hold
    for protected in (
        drafted.patient.family_name,
        IDENTIFIER_VALUE,
        "Margins clear",
        hold_reason.name,
        progress_case.patient.number,
    ):
        assert protected.encode() not in body
    if hold:
        assert hold.note.encode() not in body
    assert not AccessRecord.objects.filter(account=reader).exists()

    counts = figures(response)
    reports = counts["new-reports"]
    progress = counts["cases-in-progress"]
    held = counts["cases-held"]
    expected_hold_totals = (1, hold.raised_at, 1, 1) if hold else (0, None, 0, 0)
    assert (held["count"], held["oldest_at"], held["ahead"], held["demonstration"]) == (
        expected_hold_totals
    )
    assert held["url"] == reverse("portal:cases", query={"queue": ON_HOLD})
    assert (reports["count"], reports["oldest_at"], reports["ahead"], reports["demonstration"]) == (
        1,
        signed.signed_at,
        0,
        0,
    )
    assert (
        progress["count"],
        progress["oldest_at"],
        progress["ahead"],
        progress["demonstration"],
    ) == (
        1,
        received,
        1,
        1,
    )
    assert progress["waited"] == "1 hour"
    assert reports["waited"] == "under 1 hour"
    assert [(r.number, r.current, r.signed_at) for r in linked(portal, reports)] == [
        (drafted.number, signed.number, signed.signed_at)
    ]
    expected_status = "On hold" if hold else "Received"
    assert [(r.number, r.status, r.current) for r in linked(portal, progress)] == [
        (progress_case.number, expected_status, None)
    ]
    expected_holds = [(progress_case.number, (hold_reason.name,))] if hold else []
    assert [(r.number, r.hold_reasons) for r in linked(portal, held)] == expected_holds
    assert list(AccessRecord.objects.filter(account=reader).values_list("kind", flat=True)) == [
        AccessKind.REVEALED
    ] * (2 + len(expected_holds))


def test_each_client_opens_only_the_versions_shown_or_downloaded(
    portal, reader, make_user, clinic, signed, drafted, another_case, assistant, supervisor, signer
):
    second = second_report(another_case, assistant, supervisor, signer)
    colleague = make_user("portal-colleague", client=clinic)
    PortalAccess.objects.create(user=colleague, client=clinic, whole_organization=True)
    model = ReportVersion._meta.label_lower
    before = signed.signed_at - timedelta(seconds=1)
    after = signed.signed_at + timedelta(seconds=1)
    for kind, target, object_id, moment, capacity in (
        (AccessKind.FILE, model, str(signed.pk), before, AccessCapacity.CLIENT),
        (AccessKind.FILE, model, str(signed.pk), after, AccessCapacity.LABORATORY),
        (AccessKind.HISTORY, model, str(signed.pk), after, AccessCapacity.CLIENT),
        (AccessKind.RECORD, "cases.case", str(drafted.pk), after, AccessCapacity.CLIENT),
    ):
        AccessRecord.objects.create(
            account=reader,
            kind=kind,
            object_type=target,
            object_id=object_id,
            occurred_at=moment,
            capacity=capacity,
        )

    def new_versions():
        return {row.current for row in linked(portal, figures(home(portal))["new-reports"])}

    assert new_versions() == {signed.number, second.number}
    assert new_versions() == {signed.number, second.number}  # lists and Home do not open reports
    assert portal.head(detail(drafted)).status_code == 200
    assert portal.head(pdf(second)).status_code == 200
    assert new_versions() == {signed.number, second.number}

    assert portal.get(pdf(second)).status_code == 200
    assert new_versions() == {signed.number}
    assert portal.get(detail(drafted)).status_code == 200
    assert new_versions() == set()
    assert b"No work is waiting right now." in home(portal).content

    portal.force_login(colleague)
    assert new_versions() == {signed.number, second.number}


def test_laboratory_midnight_bounds_the_window(reader, signed, settings):
    # Choose a laboratory date different from the UTC date at real sign-out time.
    signed_at = signed.signed_at.astimezone(UTC)
    settings.TIME_ZONE = "Pacific/Honolulu" if signed_at.hour < 10 else "Pacific/Kiritimati"
    zone = ZoneInfo(settings.TIME_ZONE)
    first_date = days.laboratory_date(signed_at)
    assert first_date != signed_at.date()
    last_day_included = datetime.combine(first_date + timedelta(days=29), time.max, tzinfo=zone)
    first_day_excluded = datetime.combine(first_date + timedelta(days=30), time.min, tzinfo=zone)
    assert list(unopened_reports(reader, last_day_included).values_list("number", flat=True)) == [
        signed.number
    ]
    assert not unopened_reports(reader, first_day_excluded).exists()
    assert not unopened_reports(reader, signed_at - timedelta(microseconds=1)).exists()
    assert unopened_reports(reader, signed_at).exists()


def test_report_window_crosses_daylight_saving_in_laboratory_time(settings):
    settings.TIME_ZONE = "America/New_York"
    assert report_window_start(datetime(2026, 3, 30, 4, tzinfo=UTC)).astimezone(UTC) == datetime(
        2026, 3, 1, 5, tzinfo=UTC
    )


def test_site_and_ended_grants_apply_to_home_and_direct_lists(
    portal, reader, clinic, clinic_site, signed, accessioner, accession_args
):
    outside = ClientSite.objects.create(client=clinic, code="SOUTH", name="South office")
    case = accession_case(actor=accessioner, **accession_args(site=clinic_site))
    accession_case(actor=accessioner, **accession_args(site=outside))
    grant = reader.portal_access
    grant.whole_organization = False
    grant.save(update_fields=["whole_organization"])
    grant.sites.add(clinic_site)
    scoped = figures(home(portal))
    assert not linked(portal, scoped["new-reports"])
    assert [row.number for row in linked(portal, scoped["cases-in-progress"])] == [case.number]

    for inactive in (True, False):
        if inactive:
            clinic_site.is_active = False
            clinic_site.save(update_fields=["is_active"])
        else:
            clinic_site.is_active = True
            clinic_site.save(update_fields=["is_active"])
            grant.ends_at = timezone.now() - timedelta(days=1)
            grant.save(update_fields=["ends_at"])
        response = home(portal)
        assert response.context["work"] is None
        assert b"Your organization" in response.content and b"Your laboratory" in response.content
        for queue in (IN_PROGRESS, ON_HOLD, UNOPENED, ADDENDUM_OR_AMENDED):
            response = portal.get(reverse("portal:cases", query={"queue": queue}))
            assert response.context["page_obj"].paginator.count == 0


def test_private_search_and_invalid_queue(portal, drafted, signed):
    url = reverse("portal:cases")
    name = drafted.patient.family_name
    assert portal.get(url, {"q": name, "queue": UNOPENED}).url == url
    assert portal.get(url, {"queue": name}).context["page_obj"] is None
    assert name.encode() not in portal.get(url, {"queue": name}).content
    response = portal.post(url, {"queue": UNOPENED, "q": name})
    assert [row.current for row in response.context["page_obj"]] == [signed.number]
    assert name.encode() not in b"".join(
        chip["remove_url"].encode() for chip in response.context["active_filters"]
    )
    search_chip = next(chip for chip in response.context["active_filters"] if chip["name"] == "q")
    assert search_chip["remove_url"] == reverse("portal:cases", query={"queue": UNOPENED})
    control = next(chip for chip in response.context["active_filters"] if chip["name"] == "queue")
    assert control["remove_form"] == "case-search"
    response = portal.post(url, {"queue": UNOPENED, "remove_filter": "queue", "q": name, "page": 3})
    assert response.context["q"] == name
    assert response.context["page_obj"].paginator.count == 1
    assert response.context["inline_filters"][0].value() in (None, "")
    assert [chip["name"] for chip in response.context["active_filters"]] == ["q"]
    invalid = portal.post(url, {"queue": UNOPENED, "remove_filter": "unexpected", "q": name})
    assert invalid.context["page_obj"] is None
    assert b"unexpected" not in invalid.content
    assert name.encode() not in invalid.content


def test_unopened_reports_sort_and_page_the_filtered_versions(
    portal,
    reader,
    assistant,
    accessioner,
    accession_args,
    supervisor,
    signer,
    renderer,
    lab,
    female,
    make_user,
):
    signers = [
        signer,
        *(grant_sign_out(make_user(f"queue-signer-{index}", "pathologist")) for index in range(3)),
    ]
    expected = []
    for index in range(26):
        case = accession_case(
            actor=accessioner, **accession_args(submitter_reference=f"VERIFY-{25 - index:02}")
        )
        assigned = signers[index % len(signers)]
        expected.append(second_report(case, assistant, supervisor, assigned).number)
    expected.reverse()  # ascending reference is descending case number
    another = create_patient(actor=supervisor, sex=female, family_name="Zzanotherfamily")
    case_with_other_name = accession_case(
        actor=accessioner, **accession_args(patient=another.pk, submitter_reference="VERIFY-OTHER")
    )
    second_report(case_with_other_name, assistant, supervisor, signers[-1])
    already_open = accession_case(
        actor=accessioner, **accession_args(submitter_reference="VERIFY-OPEN")
    )
    opened = second_report(already_open, assistant, supervisor, signers[-1])
    assert portal.get(pdf(opened)).status_code == 200

    url = reverse("portal:cases")
    filters = {
        "queue": UNOPENED,
        "q": case.patient.family_name,
        "current_sort": "reference",
        "per_page": 25,
    }
    for number, choices in ((1, expected[:25]), (2, expected[25:])):
        response = portal.post(url, {**filters, "page": number})
        rows = response.context["page_obj"]
        assert rows.number == number
        assert rows.paginator.count == 26
        assert [row.current for row in rows] == choices
        assert response.context["q"] == case.patient.family_name
    reversed_sort = portal.post(url, {**filters, "sort": "-reference"})
    assert [row.current for row in reversed_sort.context["page_obj"]] == expected[::-1][:25]
    assert list(
        AccessRecord.objects.filter(
            account=reader, object_type="reports.reportversion"
        ).values_list("object_id", flat=True)
    ) == [str(opened.pk)]


@pytest.mark.parametrize("broken_name", ["REPORTS", "ADDITIONS", "HELD"])
def test_work_database_failure_rolls_back_only_the_failed_figure(
    portal, another_case, accessioner, hold_reason, monkeypatch, caplog, broken_name
):
    raised(accessioner, another_case, hold_reason)
    original = portal_work.dashboards.measure
    failed = getattr(portal_work, broken_name)

    def broken(figure, reading):
        if figure is failed:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 / 0 /* synthetic sensitive value */")
        return original(figure, reading)

    with monkeypatch.context() as patch:
        patch.setattr(portal_work.dashboards, "measure", broken)
        response = home(portal)
    assert sections(response)[failed.section]["failed"]
    assert not any(
        section["failed"] for key, section in sections(response).items() if key != failed.section
    )
    assert b"Not calculated" in response.content
    assert response.content.count(b"Some counts could not be calculated just now.") == 1
    assert b'aria-controls="queue-definitions"' in response.content
    assert b"One row per version signed today" in response.content
    assert b"The oldest case is measured from receipt" in response.content
    assert b"The oldest hold is measured from when" in response.content
    assert b"Your organization" in response.content and b"Your laboratory" in response.content
    assert set(figures(response)) == {
        "cases-in-progress",
        "new-reports",
        "cases-held",
        "addenda-and-amended-reports",
    } - {failed.key}
    assert figures(response)["cases-in-progress"]["count"] == 1
    assert f"portal.figure_failed figure={failed.key} error=DataError" in caplog.text
    assert "synthetic sensitive value" not in caplog.text
    assert not any(section["failed"] for section in sections(home(portal)).values())


def assert_home_aggregate_queries(queries):
    aggregates = [
        query["sql"]
        for query in queries
        if query["sql"].startswith("SELECT COUNT(") and "MIN(" in query["sql"]
    ]
    assert len(aggregates) == 4
    # Django wraps the aggregate for the annotated oldest hold in a subquery, with no outer aliases.
    (held,) = [sql for sql in aggregates if '"requisitions_deficiency"' in sql]
    assert 'MIN("oldest_hold")' in held
    assert held.count("FILTER (WHERE") == 2
    ordinary = [sql for sql in aggregates if sql != held]
    assert all(
        all(f'AS "{name}"' in sql for name in ("oldest", "ahead", "demonstration"))
        for sql in ordinary
    )


def test_home_query_count_and_aggregates_do_not_grow_with_cases(
    portal, signed, accessioner, accession_args
):
    reset_queries()
    with CaptureQueriesContext(connection) as one_case:
        first = home(portal)
    first_queries = list(one_case)
    for _ in range(39):
        accession_case(actor=accessioner, **accession_args())
    reset_queries()
    with CaptureQueriesContext(connection) as forty_cases:
        last = home(portal)
    assert len(first_queries) == len(forty_cases) > 0
    for queries in (first_queries, forty_cases):
        assert_home_aggregate_queries(queries)
    assert figures(first)["cases-in-progress"]["count"] == 0
    assert figures(last)["cases-in-progress"]["count"] == 39
    assert figures(first)["cases-held"]["count"] == figures(last)["cases-held"]["count"] == 0


def test_home_query_count_and_aggregates_do_not_grow_with_held_cases(
    portal, accessioner, accession_args, hold_reason
):
    def hold_case():
        return accession_case(
            actor=accessioner,
            **accession_args(
                deficiency={
                    "reason_id": hold_reason.pk,
                    "reason_revision": hold_reason.revision,
                    "holding": True,
                    "specimen_failure": False,
                    "note": "Internal intake note.",
                }
            ),
        )

    first_case = hold_case()
    reset_queries()
    with CaptureQueriesContext(connection) as one_case:
        first = home(portal)
    first_queries = list(one_case)
    url = figures(first)["cases-held"]["url"]
    query = {"q": first_case.patient.family_name, "queue": ON_HOLD, "current_sort": "-number"}
    with CaptureQueriesContext(connection) as one_row:
        assert [row.number for row in portal.post(url, query).context["page_obj"]] == [
            first_case.number
        ]
    one_row_count = len(one_row)
    other_cases = [hold_case() for _ in range(39)]
    reset_queries()
    with CaptureQueriesContext(connection) as forty_cases:
        last = home(portal)
    last_queries = list(forty_cases)
    with CaptureQueriesContext(connection) as forty_rows:
        page = portal.post(url, query).context["page_obj"]
    assert len(first_queries) == len(last_queries) > 0
    assert one_row_count == len(forty_rows) > 0
    assert page.paginator.count == 40
    assert [row.number for row in page] == [case.number for case in reversed(other_cases[-25:])]
    assert {row.hold_reasons for row in page} == {(hold_reason.name,)}
    second = portal.post(url, {**query, "page": 2}).context["page_obj"]
    assert [row.number for row in second] == [
        case.number for case in [*reversed(other_cases[:14]), first_case]
    ]
    for queries in (first_queries, last_queries):
        assert_home_aggregate_queries(queries)
    assert (
        figures(first)["cases-in-progress"]["count"] == figures(first)["cases-held"]["count"] == 1
    )
    assert figures(last)["cases-in-progress"]["count"] == figures(last)["cases-held"]["count"] == 40


def test_holds_count_each_case_once_and_show_only_frozen_open_reason_labels(
    portal, reader, case, parts, accessioner, supervisor, hold_reason, clinic, identified
):
    resolved_reason = create_reason(actor=supervisor, code="OLD", name="Prior resolved reason")
    part_reason = create_reason(actor=supervisor, code="PART", name="Container mismatch")
    admin_reason = create_reason(actor=supervisor, code="ADMIN", name="Administrative follow-up")
    old = raised(accessioner, case, resolved_reason, part=parts[1])
    whole = raised(accessioner, case, hold_reason, note="Private container narrative")
    part = raised(accessioner, case, part_reason, part=parts[0], note="Private part narrative")
    raised(accessioner, case, admin_reason, holding=False)
    participant = ClientContact.objects.create(
        client=clinic, name="Private confirmation participant", phone="+000 555 0101"
    )
    contact(accessioner, part, participant)
    participant.is_active = False
    participant.save(update_fields=["is_active"])
    with_case_label = "Revised wording for future holds"
    update_reason(
        actor=supervisor,
        reason_id=hold_reason.pk,
        expected_revision=hold_reason.revision,
        reason="Use the laboratory's updated wording.",
        name=with_case_label,
        is_active=False,
    )
    decided(accessioner, old, note="Private disposition narrative")

    response = home(portal)
    figure = figures(response)["cases-held"]
    assert (figure["count"], figure["oldest_at"]) == (1, whole.raised_at)
    assert figure["waited"] == "under 1 hour"
    for protected in (
        hold_reason.name,
        part_reason.name,
        identified.family_name,
        identified.number,
    ):
        assert protected.encode() not in response.content
    assert not AccessRecord.objects.filter(account=reader).exists()
    lookup = portal.get(figure["url"])
    record = portal.get(detail(case))
    assert [row.hold_reasons for row in lookup.context["page_obj"]] == [
        (hold_reason.name, part_reason.name)
    ]
    for page in (lookup, record):
        assert page.status_code == 200
        assert "no-store" in page["Cache-Control"]
        assert page.content.index(hold_reason.name.encode()) < page.content.index(
            part_reason.name.encode()
        )
        assert b"On hold" in page.content and b"Contact the laboratory." in page.content
        assert case.number.encode() in page.content
        for protected in (
            whole.note,
            part.note,
            "Private disposition narrative",
            participant.name,
            accessioner.username,
            IDENTIFIER_VALUE,
            case.clinical_history,
            resolved_reason.name,
            admin_reason.name,
            with_case_label,
        ):
            assert protected.encode() not in page.content
    assert not Notice.objects.exists()

    decided(accessioner, whole)
    figure = figures(home(portal))["cases-held"]
    assert (figure["count"], figure["oldest_at"]) == (1, part.raised_at)
    assert [row.hold_reasons for row in linked(portal, figure)] == [(part_reason.name,)]
    decided(accessioner, part)
    figure = figures(home(portal))["cases-held"]
    assert (figure["count"], figure["oldest_at"], figure["waited"]) == (0, None, None)
    assert not linked(portal, figure)
    assert b"No cases on hold" in portal.get(figure["url"]).content
    released = portal.get(detail(case))
    assert released.context["case"].status == "Received"
    assert not released.context["case"].hold_reasons
    assert b"Contact the laboratory." not in released.content


def test_hold_scope_checks_current_organization_site_and_grant(
    portal, reader, clinic, clinic_site, other_clinic, accessioner, accession_args, hold_reason
):
    outside_site = ClientSite.objects.create(client=clinic, code="SOUTH", name="South office")

    def held(**requisition):
        item = accession_case(actor=accessioner, **accession_args(**requisition))
        raised(accessioner, item, hold_reason)
        return item

    first = held(site=clinic_site)
    other_site = held(site=outside_site)
    no_site = held()
    foreign = held(client=other_clinic)
    cancelled = held(site=clinic_site)
    issued.cancel_case(actor=accessioner, case_id=cancelled.pk, reason="Withdrawn requisition.")
    queue_url = reverse("portal:cases", query={"queue": ON_HOLD})
    grant = reader.portal_access

    def assert_scope(allowed, refused):
        page = home(portal)
        held_figure = figures(page)["cases-held"]
        assert held_figure["count"] == len(allowed)
        assert {row.number for row in linked(portal, held_figure)} == {
            item.number for item in allowed
        }
        for item in allowed:
            assert portal.get(detail(item)).context["case"].hold_reasons == (hold_reason.name,)
        for item in refused:
            response = portal.get(detail(item))
            assert response.status_code == 404
            assert hold_reason.name.encode() not in response.content

    assert_scope([first, other_site, no_site], [foreign, cancelled])
    grant.whole_organization = False
    grant.save(update_fields=["whole_organization"])
    grant.sites.add(clinic_site)
    assert_scope([first], [other_site, no_site, foreign, cancelled])
    clinic_site.is_active = False
    clinic_site.save(update_fields=["is_active"])
    assert home(portal).context["work"] is None
    assert not portal.get(queue_url).context["page_obj"]
    assert portal.get(detail(first)).status_code == 404
    clinic_site.is_active = True
    clinic_site.save(update_fields=["is_active"])
    grant.sites.remove(clinic_site)
    assert home(portal).context["work"] is None
    assert not portal.get(queue_url).context["page_obj"]
    assert portal.get(detail(first)).status_code == 404

    type(reader).objects.filter(pk=reader.pk).update(client=other_clinic)
    moved = home(portal)
    assert moved.context["work"] is None
    assert not portal.get(queue_url).context["page_obj"]
    assert portal.get(detail(first)).status_code == 404
    PortalAccess.objects.filter(pk=grant.pk).update(whole_organization=True, client=other_clinic)
    assert_scope([foreign], [first, other_site, no_site, cancelled])


def test_clearing_hold_queue_keeps_a_recognized_private_search_without_matching_holds(
    portal, case, accessioner, accession_args, hold_reason, supervisor, female
):
    raised(accessioner, case, hold_reason)
    patient = create_patient(actor=supervisor, sex=female, family_name="Zzqueueempty")
    ready = accession_case(
        actor=accessioner, **accession_args(patient=patient.pk, submitter_reference="CHECK-739")
    )
    url = reverse("portal:cases")
    hold_url = reverse("portal:cases", query={"queue": ON_HOLD})
    for query in ("Zzqueueempty", "CHECK-739"):
        response = portal.post(url, {"q": query, "queue": ON_HOLD})
        assert response.context["q"] == query
        assert not response.context["page_obj"]
        chips = {chip["name"]: chip for chip in response.context["active_filters"]}
        assert chips["queue"]["remove_form"] == "case-search"
        assert chips["q"]["remove_url"] == hold_url
        assert query not in response.wsgi_request.get_full_path()
        assert all(query not in chip["remove_url"] for chip in chips.values())
        cleared = portal.post(
            url, {"q": query, "queue": ON_HOLD, "remove_filter": "queue", "page": "2"}
        )
        assert cleared.context["q"] == query
        assert [row.number for row in cleared.context["page_obj"]] == [ready.number]
    invalid = portal.get(url, {"queue": "unknown-hold", "sort": "number"})
    assert invalid.context["page_obj"] is None
    assert b"These filters cannot be applied" in invalid.content
    assert b"unknown-hold" not in invalid.content
    unrecognized = portal.post(url, {"q": "Unrecognized private token", "queue": ON_HOLD})
    assert not unrecognized.context["page_obj"]
    assert b"Unrecognized private token" not in unrecognized.content
    assert not unrecognized.context["q"]


def test_the_definitions_name_no_count_ahead_of_the_default_priority(portal, signed):
    """The portal's definitions are the figures as registered: they hold no count to show."""
    response = home(portal)
    assert response.context["work"]["default_priority"]
    body = response.content.decode()
    definitions = body[body.index('id="queue-definitions"') :].split("</dl>")[0]
    assert definitions.count("<dt") == len(portal_work.FIGURES)
    assert " ahead of " not in definitions
