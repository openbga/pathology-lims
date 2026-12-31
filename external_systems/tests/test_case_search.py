"""Finding a case in Cases by the number another system gave it: what matches, which cases are
listed, who sees them, and where the typed text does not go. Synthetic data only."""

import logging
import sys
from uuid import uuid4

import pytest
from django.core.signals import got_request_exception
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.views.debug import SafeExceptionReporterFilter, get_exception_reporter_class

from cases.tests.issued import cancel_case
from cases.tests.test_clinical_cases import clinical as clinical
from cases.tests.test_clinical_cases import clinical_args as clinical_args
from cases.tests.test_clinical_cases import serum as serum
from cases.tests.test_clinical_cases import urine as urine
from clients.models import IdentifierScheme
from clients.tests.test_portal_cases import cases as portal_cases
from clients.tests.test_portal_cases import numbers
from clients.tests.test_portal_cases import portal as portal
from clients.tests.test_portal_cases import reader as reader
from core.models import AccessRecord, UserPreference
from external_systems import services
from histology.tests.helpers import accession_case
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import sign
from reports.tests.conftest import signer as signer
from reports.tests.conftest import slide_case as slide_case

from .conftest import ORDER
from .test_pages import body

pytestmark = pytest.mark.django_db


@pytest.fixture
def search(client, accessioner):
    """The case numbers Cases lists for a search, with other filters where given."""
    client.force_login(accessioner)

    def run(text, **filters):
        response = client.get(reverse("cases:list"), {"q": text, **filters})
        assert response.status_code == 200
        page = response.context["page_obj"]
        found = [row["case_number"] for row in page]
        assert page.paginator.count == len(found)
        return sorted(found)

    return run


@pytest.fixture
def other_system(administrator):
    return services.create_system(
        actor=administrator, name="Other hospital", address="https://other.example.org/"
    )


@pytest.mark.parametrize("text", [ORDER, ORDER.upper(), ORDER.lower(), f"  {ORDER}\t"])
def test_a_whole_identifier_finds_its_case(search, identify, case, another_case, text):
    assert search(text) == []
    identify()
    assert search(text) == [case.number]


@pytest.mark.parametrize(
    "text",
    [ORDER[:-1], ORDER[1:], "0042", "ord  0042/A-ü", "ord0042/A-ü", "ord 0042-A-ü", "%", "_"],
)
def test_part_of_an_identifier_or_other_punctuation_finds_nothing(search, identify, text):
    identify()
    assert search(text) == []


def test_every_case_with_the_identifier_is_listed_once(
    search, identify, case, another_case, other_system
):
    encounter = IdentifierScheme.objects.create(kind="case", code="ENC", name="Encounter")
    identify()
    identify(system_id=other_system.pk)
    identify(scheme_id=encounter.pk)
    assert search(ORDER) == [case.number]
    identify(case_id=another_case.pk, system_id=other_system.pk, scheme_id=encounter.pk)
    assert search(ORDER) == sorted([case.number, another_case.number])


def test_a_number_or_reference_still_finds_its_case_and_filters_narrow(
    search, identify, accessioner, accession_args, case, other_clinic
):
    # The identifier of one case is the reference of a second, and holds the number of a third.
    referred = accession_case(actor=accessioner, **accession_args(submitter_reference=ORDER))
    identify()
    assert search(ORDER) == sorted([case.number, referred.number])
    assert search(case.number[-4:]) == [case.number]
    identify(case_id=referred.pk, value=case.number)
    assert search(case.number) == sorted([case.number, referred.number])
    assert search(ORDER, client=case.client_id, status="open") == sorted(
        [case.number, referred.number]
    )
    assert search(ORDER, client=other_clinic.pk) == []
    assert search(ORDER, status="cancelled") == []


def test_signed_out_cancelled_and_clinical_cases_are_found(
    search, client, identify, accessioner, case, slide_case, signer, clinical_args
):
    signed, _slide = slide_case
    specimens = accession_case(actor=accessioner, **clinical_args())
    for found in (signed, specimens):
        identify(case_id=found.pk)
    identify()
    sign(signer, signed)
    cancel_case(actor=accessioner, case_id=case.pk, reason="Accessioned twice")
    assert search(ORDER) == sorted([case.number, signed.number, specimens.number])
    assert search(ORDER, status="cancelled") == [case.number]
    listed = client.get(reverse("cases:list"), {"q": ORDER}).context["page_obj"]
    assert {row["case_number"]: row["status_label"] for row in listed}[case.number] == "Cancelled"
    assert search(ORDER, status="signed_out") == [signed.number]
    assert client.get(reverse("external_systems:identifiers", args=[case.pk])).status_code == 404


def test_an_identifier_outlives_its_system_and_scheme(search, identify, change, case, order_scheme):
    identify()
    change(is_active=False)
    IdentifierScheme.objects.filter(pk=order_scheme.pk).update(is_active=False)
    assert search(ORDER) == [case.number]


def test_a_removed_identifier_finds_the_case_only_through_another_entry(
    search, identify, accessioner, case, another_case, other_system
):
    first = identify()
    second = identify(system_id=other_system.pk)
    identify(case_id=another_case.pk)
    for identifier, found in (
        (first, sorted([case.number, another_case.number])),
        (second, [another_case.number]),
    ):
        services.remove_identifier(
            actor=accessioner,
            case_id=case.pk,
            identifier_id=identifier.pk,
            reason="Another case's order",
        )
        assert search(ORDER) == found
    identify()
    assert search(ORDER) == sorted([case.number, another_case.number])


@pytest.mark.parametrize("role", ["pathologist", "histotechnologist", "billing", "supervisor"])
def test_each_staff_role_finds_it_and_only_opening_the_case_is_recorded(
    client, make_user, identify, case, role
):
    identify()
    staff = make_user("reader", role)
    client.force_login(staff)
    response = client.get(reverse("cases:list"), {"q": ORDER})
    assert [row["case_number"] for row in response.context["page_obj"]] == [case.number]
    assert not AccessRecord.objects.exists()
    client.get(reverse("cases:detail", args=[case.pk]))
    assert AccessRecord.objects.filter(account=staff).exists()


def test_a_portal_search_does_not_match_it(client, portal, identify, case):
    identify()
    assert numbers(portal.post(portal_cases(), {"q": case.submitter_reference or case.number}))
    assert not numbers(portal.post(portal_cases(), {"q": ORDER}))
    assert portal.get(reverse("cases:list"), {"q": ORDER}).status_code == 403


def test_the_rows_do_not_show_the_identifier_or_that_it_matched(
    client, accessioner, identify, case
):
    identify()
    client.force_login(accessioner)
    listing = reverse("cases:list")

    def rows(text):
        page = body(client, f"{listing}?q={text}")
        return page[page.index("<tbody") : page.index("</tbody>")]

    # The same row as a search by the case number, but for the way back to this search.
    by_identifier = rows(ORDER.upper().replace(" ", "%20"))
    assert case.number in by_identifier
    assert ORDER not in by_identifier and "identifier" not in by_identifier.lower()
    row = client.get(listing, {"q": ORDER}).context["page_obj"][0]
    assert row == client.get(listing, {"q": case.number}).context["page_obj"][0]
    assert ORDER not in str(row)


def test_the_typed_text_is_not_logged_saved_or_reported(
    client, accessioner, identify, case, caplog, monkeypatch, settings
):
    # Not written in this file, whose lines an error report quotes.
    typed = uuid4().hex
    identify(value=typed)
    client.force_login(accessioner)
    with caplog.at_level(logging.DEBUG, logger="pathology_lims"):
        client.get(reverse("cases:list"), {"q": typed, "per_page": 50, "sort": "number"})
    assert "cases/" in caplog.text and typed not in caplog.text
    saved = UserPreference.objects.filter(user=accessioner)
    assert saved.filter(key="page:cases:list").exists()
    assert typed not in str(list(saved.values_list("key", "value")))

    # An error in the search itself, reported as a deployment that turns error reports on would.
    settings.DEBUG = False
    monkeypatch.setattr(SafeExceptionReporterFilter, "get_safe_settings", lambda self: {})

    def fails(text):
        raise ValueError(f"cannot search {text}")

    monkeypatch.setattr("cases.views.cases_identified_by", fails)
    client.raise_request_exception = False
    caught = {}

    def keep(sender, request, **kwargs):
        reporter = get_exception_reporter_class(request)(request, *sys.exc_info())
        caught["reports"] = reporter.get_traceback_text() + reporter.get_traceback_html()

    got_request_exception.connect(keep)
    try:
        caplog.clear()
        assert client.get(reverse("cases:list"), {"q": typed}).status_code == 500
    finally:
        got_request_exception.disconnect(keep)
    assert "ValueError" in caught["reports"]
    assert typed not in caught["reports"] and typed not in caplog.text


def test_a_search_adds_no_query(client, accessioner, identify, case, another_case):
    identify()
    identify(case_id=another_case.pk)
    client.force_login(accessioner)
    listing = reverse("cases:list")
    client.get(listing)
    with CaptureQueriesContext(connection) as plain:
        client.get(listing)
    with CaptureQueriesContext(connection) as searched:
        assert client.get(listing, {"q": ORDER}).context["page_obj"].paginator.count == 2
    assert len(searched) <= len(plain)


def test_the_search_box_and_its_help_name_the_identifier(client, accessioner):
    client.force_login(accessioner)
    response = client.get(reverse("cases:list"))
    assert "other system number" in response.context["placeholder"]
    help_text = response.content.decode()
    assert "Never type a patient’s identifier here." in help_text
