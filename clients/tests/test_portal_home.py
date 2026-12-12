"""Portal work counts use the same authorized rows as their linked lists."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases import days
from cases.tests import issued
from catalog.models import Priority
from clients import portal_work
from clients.models import ClientSite, PortalAccess
from clients.portal_cases import IN_PROGRESS, UNOPENED, report_window_start, unopened_reports
from clients.tests import test_portal_cases as portal_cases
from clients.tests.test_portal_cases import detail, pdf
from core.models import AccessCapacity, AccessKind, AccessRecord
from histology.tests.helpers import accession_case
from patients.services import create_patient
from reports.models import ReportVersion
from reports.tests.conftest import *  # noqa: F403 - issue real signed reports with these fixtures
from reports.tests.conftest import IDENTIFIER_VALUE, grant_sign_out, sign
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


def figures(response):
    return {figure["key"]: figure for figure in response.context["work"]["figures"]}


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


def test_figures_link_to_their_exact_rows_with_age_priority_and_demo(
    portal, reader, signed, drafted, supervisor, accessioner, accession_args, other_clinic, received
):
    urgent = Priority.objects.create(code="RUSH", name="Rush", position=1)
    progress_case = accession_case(
        actor=accessioner, **accession_args(demonstration=True, priority=urgent)
    )
    cancelled = accession_case(actor=accessioner, **accession_args())
    issued.cancel_case(actor=supervisor, case_id=cancelled.pk, reason="Withdrawn request.")
    accession_case(actor=accessioner, **accession_args(client=other_clinic))

    response = home(portal)
    body = response.content
    assert body.index(b"portal-work-heading") < body.index(b"portal-organization-heading")
    assert b"Calculated" in body
    assert b"1 ahead of Routine" in body and b"1 demonstration record" in body
    for protected in (drafted.patient.family_name, IDENTIFIER_VALUE, "Margins clear"):
        assert protected.encode() not in body
    assert not AccessRecord.objects.filter(account=reader).exists()

    counts = figures(response)
    reports = counts["new-reports"]
    progress = counts["cases-in-progress"]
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
    assert [(r.number, r.status, r.current) for r in linked(portal, progress)] == [
        (progress_case.number, "Received", None)
    ]
    assert list(AccessRecord.objects.filter(account=reader).values_list("kind", flat=True)) == [
        AccessKind.REVEALED,
        AccessKind.REVEALED,
    ]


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
        for queue in (IN_PROGRESS, UNOPENED):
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


def test_work_database_failure_rolls_back_only_the_failed_figure(
    portal, another_case, monkeypatch, caplog
):
    original = portal_work.dashboards.measure

    def broken(figure, reading):
        if figure is portal_work.REPORTS:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 / 0 /* synthetic sensitive value */")
        return original(figure, reading)

    with monkeypatch.context() as patch:
        patch.setattr(portal_work.dashboards, "measure", broken)
        response = home(portal)
    assert response.context["work"]["failed"]
    assert b"Not calculated" in response.content
    assert b'aria-controls="queue-definitions"' in response.content
    assert b"One row per version signed today" in response.content
    assert b"The oldest case is measured from receipt" in response.content
    assert b"Your organization" in response.content and b"Your laboratory" in response.content
    assert set(figures(response)) == {"cases-in-progress"}
    assert figures(response)["cases-in-progress"]["count"] == 1
    assert "portal.figure_failed figure=new-reports error=DataError" in caplog.text
    assert "synthetic sensitive value" not in caplog.text
    assert not home(portal).context["work"]["failed"]


def test_home_query_count_and_aggregates_do_not_grow_with_cases(
    portal, signed, accessioner, accession_args
):
    with CaptureQueriesContext(connection) as one_case:
        first = home(portal)
    for _ in range(39):
        accession_case(actor=accessioner, **accession_args())
    with CaptureQueriesContext(connection) as forty_cases:
        last = home(portal)
    assert len(one_case) == len(forty_cases)
    for queries in (one_case, forty_cases):
        aggregates = [query["sql"] for query in queries if 'AS "demonstration"' in query["sql"]]
        assert len(aggregates) == 2
        assert all('AS "ahead"' in sql and 'AS "oldest"' in sql for sql in aggregates)
    assert figures(first)["cases-in-progress"]["count"] == 0
    assert figures(last)["cases-in-progress"]["count"] == 39
