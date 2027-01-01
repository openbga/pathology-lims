"""Signed versions the ordering practice has not opened: what each signature records, when a
version is listed, the dashboard figure and the list it opens, and what Report delivery says."""

from datetime import UTC, datetime, time, timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.db import DatabaseError, connection, transaction
from django.test import Client as Browser
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from cases.days import laboratory_date, laboratory_zone
from catalog.models import Priority
from clients.models import ClientSite, Clinician, ClinicianAffiliation, PortalAccess
from clients.portal_cases import portal_versions
from core import lab_profile
from core.models import AccessRecord
from histology.tests.helpers import accession_case
from reports import copies, delivery, opening
from reports.delivery_selectors import delivery_destinations
from reports.models import ReportFollowUp, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import sign
from reports.tests.test_database import insert_file, insert_version
from reports.tests.test_delivery import add, recording, withdrawal
from signout.diagnosis import save_diagnosis
from signout.services import assign_case
from signout.tests.conftest import gross_all

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]
LIST = reverse("reports:unopened")
LATE = "reports_not_opened_past_limit"
PILL = "Past limit"
UNREACHABLE = "No portal account of the ordering organization can open it now"


@pytest.fixture
def account(make_user, clinic):
    """A portal account of the ordering organization, or of `client`, for these sites or for the
    whole organization."""

    def make(name, *sites, client=clinic):
        user = make_user(name, client=client)
        access = PortalAccess.objects.create(user=user, client=client, whole_organization=not sites)
        access.sites.set(sites)
        return user

    return make


@pytest.fixture
def issue(accessioner, assistant, accession_args, supervisor, signer, lab):
    """A case of the ordering organization signed out, with any Portal, print or fax copies."""

    def make(*recipients, **changes):
        case = accession_case(actor=accessioner, **accession_args(**changes))
        gross_all(assistant, case)
        assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
        save_diagnosis(
            actor=signer,
            case_id=case.pk,
            parts=list(case.parts.values_list("pk", flat=True)),
            text="Synthetic diagnosis.",
        )
        for link, method in recipients:
            add(accessioner, case, link, method)
        sign(signer, case)
        return ReportVersion.objects.get(report__case=case)

    return make


@pytest.fixture
def affiliated():
    def make(client, site=None):
        clinician = Clinician.objects.create(family_name="Zzrecipient", given_names="Qqcopy")
        return ClinicianAffiliation.objects.create(clinician=clinician, client=client, site=site)

    return make


@pytest.fixture
def limit(lab, make_user):
    admin = make_user("limits", "admin")

    def save(days):
        lab_profile.save_unopened_report_limit(actor=admin, days=days, reason="Invented policy.")

    return save


@pytest.fixture
def listed(accessioner):
    def read():
        rows = opening.unopened_versions(accessioner).order_by("follow_up__waits_from", "pk")
        return list(rows)

    return read


def case_of(version):
    return version.report.case


def browser(user):
    found = Browser()
    found.force_login(user)
    return found


def open_case(user, version):
    assert browser(user).get(reverse("portal:case", args=[case_of(version).pk])).status_code == 200


def end_access(user):
    PortalAccess.objects.filter(user=user).update(ends_at=timezone.now() - timedelta(minutes=1))


def amended(signer, version, text="Updated site"):
    facts = amendment(signer, case_of(version), version, values=(("site:A", text),))
    return ReportVersion.objects.get(pk=facts.pk)


def deliver(actor, version):
    (row,) = [row for row in delivery_destinations(actor, version.pk) if row.pending]
    return delivery.record_delivery(**recording(actor, version, row)), row


def main(response):
    assert response.status_code == 200
    body = response.content.decode().split("<main ", 1)[1].split("</main>", 1)[0]
    return " ".join(body.split())


def follow_up(version):
    return ReportFollowUp.objects.values_list("could_open", "waits_from").get(version=version)


# --- Opened ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("page", ["case", "download", "download_data"])
def test_the_case_page_and_each_download_open_a_version(issue, account, listed, page):
    reader = account("reader")
    version, other = issue(), issue()
    assert follow_up(version) == (True, version.signed_at)
    assert listed() == [version, other]
    key = case_of(version).pk if page == "case" else version.number
    url = reverse(f"portal:{page}", args=[key])
    portal = browser(reader)
    # A list, and a request that gets no page, open nothing.
    portal.get(reverse("portal:cases"), {"queue": "not-opened"})
    portal.head(url)
    assert listed() == [version, other]
    assert portal.get(url).status_code == 200
    assert listed() == [other]
    read = AccessRecord.objects.get(object_type="reports.reportversion", account=reader)
    assert read.client_at_read_id == reader.client_id
    assert opening.opening_of(version.pk).first_opened_at == read.occurred_at


def test_reads_by_staff_and_by_other_organizations_do_not_count(
    issue, account, affiliated, listed, other_clinic, accessioner, viewer_signer
):
    account("reader")
    version = issue((affiliated(other_clinic), "portal"))
    open_case(account("elsewhere", client=other_clinic), version)
    page = browser(accessioner).get(reverse("reports:delivery", args=[version.number]))
    assert "Not opened in the portal" in main(page)
    assert (
        browser(viewer_signer).get(reverse("reports:download", args=[version.number])).status_code
        == 200
    )
    reads = AccessRecord.objects.filter(
        object_type="reports.reportversion", object_id=str(version.pk)
    )
    assert set(reads.values_list("capacity", "client_at_read_id")) == {
        ("client", other_clinic.pk),
        ("laboratory", None),
    }
    assert listed() == [version]


def test_an_account_moved_or_deactivated_after_it_opened_the_report_changes_nothing(
    issue, account, listed, other_clinic
):
    first, second = account("first"), account("second")
    version, other = issue(), issue()
    open_case(first, version)
    open_case(second, other)
    opened_at = opening.opening_of(version.pk).first_opened_at
    User.objects.filter(pk=first.pk).update(client=other_clinic)
    User.objects.filter(pk=second.pk).update(is_active=False)
    assert listed() == []
    assert opening.opening_of(version.pk) == opening.Opening(opened_at, False)
    # A later reading does not move the first one.
    open_case(account("third"), version)
    assert opening.opening_of(version.pk) == opening.Opening(opened_at, True)


def test_a_portal_copy_at_another_site_of_the_same_organization_counts(
    issue, account, affiliated, listed, clinic, clinic_site, accessioner
):
    south = ClientSite.objects.create(client=clinic, name="South office")
    at_site, at_south = account("north", clinic_site), account("south", south)
    version = issue((affiliated(clinic, south), "portal"), site=clinic_site)
    end_access(at_site)
    assert listed() == [version]
    # Only the copy still gives access.
    assert opening.opening_of(version.pk) == opening.Opening(None, True)
    open_case(at_south, version)
    assert listed() == []
    # A withdrawn copy gives no access, and what was read before stays read.
    (copy,) = case_of(version).copies.all()
    delivery.withdraw_copy(**withdrawal(accessioner, copy))
    found = opening.opening_of(version.pk)
    assert found.first_opened_at is not None and not found.can_open


# --- What the signature records -------------------------------------------------------------------


def test_a_site_grant_follows_only_the_orders_of_its_active_site(
    issue, account, listed, clinic, clinic_site
):
    south = ClientSite.objects.create(client=clinic, name="South office")
    account("north", clinic_site)
    here, there, nowhere = issue(site=clinic_site), issue(site=south), issue()
    assert listed() == [here]
    assert follow_up(there) == follow_up(nowhere) == (False, None)
    ClientSite.objects.filter(pk=clinic_site.pk).update(is_active=False)
    assert listed() == [here] and not opening.opening_of(here.pk).can_open


def test_who_can_open_a_version_agrees_with_what_the_portal_shows_each_account(
    issue, account, affiliated, clinic, clinic_site, other_clinic
):
    """clients.portal.readers turns the portal's own rule around: the two may not drift apart."""
    second = ClientSite.objects.create(client=clinic, name="South office", code="ZZSO")
    versions = [
        issue(site=clinic_site),
        issue(site=None),
        issue((affiliated(clinic, second), "portal"), site=clinic_site),
        issue(client=other_clinic),
    ]
    reader = account("reader", clinic_site)
    access = reader.portal_access
    past = timezone.now() - timedelta(minutes=1)

    def shown():
        user = User.objects.get(pk=reader.pk)
        visible = set(portal_versions(user).values_list("pk", flat=True))
        can = opening.with_access(ReportVersion.objects.all()).values_list("pk", "can_open")
        assert {pk for pk, can_open in can if can_open} == visible
        return [version.pk in visible for version in versions]

    def change(instance, **values):
        type(instance).objects.filter(pk=instance.pk).update(**values)

    assert shown() == [True, False, True, False]
    access.sites.set([second])
    assert shown() == [False, False, True, False]
    access.sites.set([])
    assert shown() == [False] * 4
    access.sites.set([clinic_site, second])
    change(clinic_site, is_active=False)
    assert shown() == [False, False, True, False]
    change(access, whole_organization=True)
    assert shown() == [True, True, True, False]
    for instance, off, on in (
        (access, {"ends_at": past}, {"ends_at": None}),
        (reader, {"is_active": False}, {"is_active": True}),
    ):
        change(instance, **off)
        assert shown() == [False] * 4
        change(instance, **on)
        assert shown() == [True, True, True, False]
    change(reader, client=other_clinic)  # the move clears the grant
    assert shown() == [False] * 4


def test_a_report_nobody_could_open_when_it_was_signed_is_never_listed(
    issue, account, affiliated, listed, clinic, other_clinic, clinic_site, make_user
):
    account("elsewhere", client=other_clinic)
    make_user("no-access", client=clinic)
    ended, inactive = account("ended"), account("inactive")
    end_access(ended)
    User.objects.filter(pk=inactive.pk).update(is_active=False)
    south = ClientSite.objects.create(client=clinic, name="South office")
    account("south", south)
    # A Portal copy is not the order: it does not make the version followed.
    version = issue((affiliated(clinic, south), "portal"), site=clinic_site)
    assert follow_up(version) == (False, None) and opening.opening_of(version.pk).can_open
    # Access given or renewed later does not add it.
    PortalAccess.objects.filter(user=ended).update(ends_at=None)
    account("later")
    assert listed() == []


def test_a_version_stays_listed_when_nobody_can_open_it_any_longer(
    client, issue, account, listed, accessioner, limit
):
    limit(3)
    ending, leaving = account("ending"), account("leaving")
    version = issue()
    client.force_login(accessioner)
    page = reverse("reports:delivery", args=[version.number])
    for change in (
        lambda: end_access(ending),
        lambda: User.objects.filter(pk=leaving.pk).update(is_active=False),
    ):
        assert "An account can open it" in main(client.get(LIST))
        assert "Not opened in the portal" in main(client.get(page))
        change()
    assert listed() == [version]
    for url in (LIST, page):
        assert UNREACHABLE in main(client.get(url))


# --- Delivered by hand ----------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["print", "fax"])
@pytest.mark.parametrize(
    ("ordered_at", "sent_to", "counts"),
    [
        ("north", "whole", True),
        ("north", "north", True),
        ("north", "south", False),
        ("north", "elsewhere", False),
        (None, "whole", True),
        (None, "north", False),
    ],
)
def test_which_deliveries_take_a_version_off_the_list(
    issue,
    account,
    affiliated,
    listed,
    clinic,
    clinic_site,
    other_clinic,
    accessioner,
    method,
    ordered_at,
    sent_to,
    counts,
):
    account("reader")
    south = ClientSite.objects.create(client=clinic, name="South office")
    link = {
        "whole": lambda: affiliated(clinic),
        "north": lambda: affiliated(clinic, clinic_site),
        "south": lambda: affiliated(clinic, south),
        "elsewhere": lambda: affiliated(other_clinic),
    }[sent_to]()
    version = issue((link, method), site=clinic_site if ordered_at else None)
    assert listed() == [version]
    recorded, destination = deliver(accessioner, version)
    assert listed() == ([] if counts else [version])
    corrected = delivery.record_delivery(
        **recording(accessioner, version, destination),
        supersedes_id=recorded.pk,
        reason="Correct the synthetic entry.",
    )
    assert listed() == ([] if counts else [version])
    delivery.void_delivery(
        actor=accessioner,
        version_id=version.pk,
        destination_id=destination.pk,
        seen=recording(accessioner, version, destination)["seen"],
        supersedes_id=corrected.pk,
        reason="Entered in error.",
    )
    assert listed() == [version]
    assert follow_up(version) == (True, version.signed_at)


# --- Amendments and addenda -----------------------------------------------------------------------


def test_each_amendment_of_an_unopened_version_waits_from_the_first_signing(
    issue, account, listed, signer
):
    reader = account("reader")
    original = issue()
    first = amended(signer, original)
    second = amended(signer, first, "Another site")
    assert original.signed_at < first.signed_at < second.signed_at
    assert follow_up(first) == follow_up(second) == (True, original.signed_at)
    assert listed() == [second]
    open_case(reader, second)
    # An amendment of a version somebody opened starts its own count.
    third = amended(signer, second, "A third site")
    assert follow_up(third) == (True, third.signed_at)
    assert listed() == [third]


def test_an_amendment_signed_after_the_access_ended_is_still_followed(
    issue, account, listed, signer
):
    reader = account("reader")
    unopened, opened = issue(), issue()
    open_case(reader, opened)
    end_access(reader)
    carried, dropped = amended(signer, unopened), amended(signer, opened)
    assert follow_up(carried) == (False, unopened.signed_at)
    assert follow_up(dropped) == (False, None)
    assert listed() == [carried]
    assert follow_up(amended(signer, carried, "Another site")) == (False, unopened.signed_at)


@pytest.mark.parametrize("ended", [False, True])
def test_an_amendment_after_a_recorded_delivery_waits_from_its_own_signing(
    issue, account, affiliated, listed, clinic, accessioner, signer, ended
):
    reader = account("reader")
    version = issue((affiliated(clinic), "print"))
    deliver(accessioner, version)
    if ended:
        end_access(reader)
    later = amended(signer, version)
    assert follow_up(later) == ((False, None) if ended else (True, later.signed_at))
    assert listed() == ([] if ended else [later])


def test_an_addendum_is_followed_beside_the_version_it_supplements(issue, account, listed, signer):
    reader = account("reader")
    version = issue()
    added = ReportVersion.objects.get(pk=addendum(signer, case_of(version), version).pk)
    assert follow_up(added) == (True, added.signed_at)
    assert listed() == [version, added]
    browser(reader).get(reverse("portal:download", args=[added.number]))
    assert listed() == [version]


# --- The limit, the figure and the list -----------------------------------------------------------


def at(moment):
    """Both pages drawn at `moment`."""
    clock = SimpleNamespace(
        now=lambda: moment.astimezone(UTC),
        localtime=timezone.localtime,
        override=timezone.override,
    )
    return patch.multiple("core.views", timezone=clock), patch.multiple(
        "reports.unopened_queue", timezone=clock
    )


def figure(client, **query):
    response = client.get(reverse("dashboard"), query)
    assert response.status_code == 200 and not response.context["failed"]
    return {item["key"]: item for item in response.context["figures"]}.get(LATE)


def numbers(reader, url=LIST, **query):
    response = reader.get(url, query) if query else reader.get(url)
    assert response.status_code == 200
    return [row["number"] for row in response.context["page_obj"]]


def late(client):
    """What the figure counts, which must be what each of its lists shows."""
    item = figure(client)
    found = numbers(client, item["url"])
    assert item["count"] == len(found)
    assert item["ahead"] == len(numbers(client, item["ahead_url"]))
    return found


def later(version, days, clock=time(12)):
    """This time of day in the laboratory, `days` after the version was signed."""
    day = laboratory_date(version.signed_at) + timedelta(days=days)
    return datetime.combine(day, clock, tzinfo=laboratory_zone())


def test_a_version_is_late_only_after_the_last_day_of_the_limit(
    client, issue, account, accessioner, routine, limit
):
    account("reader")
    urgent = Priority.objects.create(code="RUSH", name="Rush", position=routine.position - 1)
    first = issue(priority=urgent)
    second = issue(demonstration=True)
    both = [first.number, second.number]
    limit(3)
    client.force_login(accessioner)
    for days, clock, expected in (
        (0, time(23, 59), []),
        (3, time(23, 59), []),
        (4, time(0, 1), both),
    ):
        dashboard, queue = at(later(first, days, clock))
        with dashboard, queue, timezone.override("Asia/Tokyo"):
            assert late(client) == expected
            drawn = main(client.get(LIST))
            assert drawn.count(PILL) == len(expected)
            assert f"{days} day" in drawn
            assert "The limit is 3 days from signing." in drawn
    dashboard, queue = at(later(first, 4))
    with dashboard, queue:
        item = figure(client)
        assert (item["oldest_at"], item["ahead"], item["demonstration"]) == (first.signed_at, 1, 1)
        assert item["setting"] == "3 days" and item["oldest_word"] == "waiting"
        assert numbers(client, item["ahead_url"]) == [first.number]
        # A change applies at once.
        limit(4)
        assert late(client) == []
        limit(1)
        assert late(client) == both


def test_without_a_limit_nothing_is_late_and_a_saved_address_says_so(
    client, issue, account, accessioner, limit
):
    account("reader")
    version = issue()
    client.force_login(accessioner)
    dashboard, queue = at(later(version, 40))
    with dashboard, queue:
        home = client.get(reverse("dashboard"))
        assert LATE not in {item["key"] for item in home.context["figures"]}
        assert "Days before an unopened report counts as late on Laboratory profile" in " ".join(
            home.content.decode().split()
        )
        drawn = main(client.get(LIST))
        assert "40 days" in drawn and PILL not in drawn
        assert 'name="limit"' not in drawn and "The limit is" not in drawn
        asked = client.get(LIST, {"limit": "over"})
        assert asked.context["page_obj"].paginator.count == 0
        assert "has not set a limit for unopened reports" in asked.content.decode()
        limit(5)
        assert late(client) == [version.number]
        assert 'name="limit"' in main(client.get(LIST))
        limit(None)
        assert figure(client) is None and numbers(client, limit="over") == []


def test_the_list_filters_and_shows_no_patient(
    client, issue, account, accessioner, patient, clinic, clinic_site, other_clinic, limit
):
    limit(2)
    account("reader"), account("elsewhere", client=other_clinic)
    here, there = issue(site=clinic_site), issue(client=other_clinic)
    client.force_login(accessioner)
    assert numbers(client) == [here.number, there.number]
    assert numbers(client, client=clinic.pk) == [here.number]
    assert numbers(client, client=other_clinic.pk) == [there.number]
    assert numbers(client, q=there.number) == [there.number]
    assert numbers(client, q=patient.family_name) == numbers(client, limit="unknown") == []
    assert numbers(client, ahead="yes") == numbers(client, limit="over") == []
    assert numbers(client, sort="-waiting") == [there.number, here.number]
    response = client.get(LIST)
    drawn = main(response)
    assert clinic.name in drawn and clinic_site.name in drawn
    assert reverse("reports:delivery", args=[here.number]) in drawn
    for private in (patient.family_name, patient.given_names, patient.number, "Synthetic diag"):
        assert private not in response.content.decode()
    # A cancelled access or a list leaves no record of a read.
    assert not AccessRecord.objects.filter(account=accessioner).exists()


@pytest.mark.parametrize("role", ["supervisor", "client_services", "admin"])
def test_the_roles_of_report_delivery_open_the_list(client, make_user, issue, account, role, limit):
    limit(1)
    account("reader")
    version = issue()
    client.force_login(make_user("follows", role))
    response = client.get(LIST)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert numbers(client) == [version.number]
    assert client.post(LIST).status_code == 405
    shown = figure(client, **({"role": "client_services"} if role == "admin" else {}))
    assert (shown is None) is (role == "supervisor")


@pytest.mark.parametrize("role", ["pathologist", "histotechnologist", "billing", "portal"])
def test_nobody_else_opens_it(client, make_user, issue, account, role, limit):
    limit(1)
    reader = account("reader")
    issue()
    assert client.get(LIST).status_code == 302
    client.force_login(reader if role == "portal" else make_user("other", role))
    assert client.get(LIST).status_code == 403
    if role != "portal":
        assert figure(client) is None


def test_one_version_and_forty_take_the_same_queries(
    client, accessioner, accession_args, signer, account, limit, lab
):
    account("reader")
    limit(3)
    client.force_login(accessioner)

    def raw():
        # A complete synthetic version, without the time a real signature takes.
        case = accession_case(actor=accessioner, **accession_args())
        version_id, _ = insert_version(case, signer, at=timezone.now())
        insert_file(version_id)
        version = ReportVersion.objects.get(pk=version_id)
        copies.freeze(version, ())
        opening.record(version)
        return version

    first = raw()
    dashboard, queue = at(later(first, 9))

    def measured(expected):
        with CaptureQueriesContext(connection) as home:
            item = figure(client)
        with CaptureQueriesContext(connection) as listing:
            page = client.get(item["url"]).context["page_obj"]
        assert item["count"] == page.paginator.count == expected
        return len(home), len(listing)

    with dashboard, queue:
        figure(client), client.get(LIST)
        one = measured(1)
        for _ in range(39):
            raw()
        assert measured(40) == one


# --- Report delivery ------------------------------------------------------------------------------


def test_report_delivery_says_when_the_practice_first_opened_it_and_never_who(
    client, issue, account, accessioner
):
    reader = account("invented-reader")
    version = issue()
    client.force_login(accessioner)
    url = reverse("reports:delivery", args=[version.number])
    assert "Not opened in the portal" in main(client.get(url))
    open_case(reader, version)
    first = opening.opening_of(version.pk).first_opened_at
    browser(reader).get(reverse("portal:download", args=[version.number]))
    # When nobody can open it any longer, the first opening is still what it says.
    end_access(reader)
    drawn = main(client.get(url))
    shown = timezone.localtime(first, laboratory_zone()).strftime("%Y-%m-%d %H:%M")
    assert f"{shown}</time>" in drawn.split("First opened in the portal")[1][:200]
    assert reader.username not in drawn and UNREACHABLE not in drawn


# --- The database's rules -------------------------------------------------------------------------


def refused(match, action):
    with pytest.raises(DatabaseError, match=match), transaction.atomic():
        action()


def test_the_database_keeps_what_a_signature_recorded(
    accessioner, accession_args, signer, another_case, lab, issue, account
):
    guard = import_module("reports.migrations.0032_report_follow_up_rules").REVERSE_GUARD
    issue()  # nobody could open it, so unapplying the migration would lose nothing
    with connection.cursor() as cursor:
        cursor.execute(guard)
    account("reader")
    kept = ReportFollowUp.objects.filter(version=issue())
    refused("never changed or deleted", lambda: kept.update(could_open=False))
    refused("never changed or deleted", kept.delete)
    version_id, _ = insert_version(another_case, signer)
    insert_file(version_id)
    version = ReportVersion.objects.get(pk=version_id)
    for could_open, waits_from in (
        (True, version.signed_at - timedelta(days=1)),
        (False, version.signed_at),
        (True, None),
    ):
        refused(
            "waits from its signing|report_follow_up_waits",
            lambda opened=could_open, since=waits_from: ReportFollowUp.objects.create(
                version=version, could_open=opened, waits_from=since
            ),
        )
    # A version signed before this was recorded is not followed, and its page says nothing of it.
    assert opening.opening_of(version.pk) is None
    page = browser(accessioner).get(reverse("reports:delivery", args=[version.number]))
    assert "Opened by the ordering organization" not in main(page)
    with connection.cursor() as cursor:
        refused("Refusing to unapply reports.0032", lambda: cursor.execute(guard))


def test_only_a_portal_read_names_an_organization(account, make_user, clinic):
    values = {"kind": "record", "object_type": "cases.case", "object_id": "1"}
    staff = make_user("staff", "client_services")
    refused(
        "access_record_client_portal",
        lambda: AccessRecord.objects.create(
            account=staff, capacity="laboratory", client_at_read_id=clinic.pk, **values
        ),
    )
    guard = import_module("core.migrations.0018_access_record_client").GUARD
    with connection.cursor() as cursor:
        cursor.execute(guard)
        AccessRecord.objects.create(
            account=account("reader"), capacity="client", client_at_read_id=clinic.pk, **values
        )
        refused("Refusing to unapply core.0018", lambda: cursor.execute(guard))
