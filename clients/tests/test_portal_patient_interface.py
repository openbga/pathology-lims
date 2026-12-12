"""Patient facts delivered to the case detail, case lists and their search form."""

from datetime import date, timedelta

import pytest
from django.utils import timezone

from catalog.services import create_reason
from clients.models import ClientSite
from clients.portal_cases import ADDENDUM_OR_AMENDED, UNOPENED
from core.models import AccessCapacity, AccessKind, AccessRecord
from histology.tests.helpers import accession_case
from patients.models import Patient
from patients.services import _record_patient, create_patient
from reports.tests.addenda import addendum
from reports.tests.conftest import *  # noqa: F403 - issue real signed reports with these fixtures
from requisitions.tests.helpers import raised

from . import test_portal_cases as portal_cases
from .test_portal_cases import cases, detail, numbers
from .test_portal_home import figures, home, second_report

pytestmark = pytest.mark.django_db
portal = portal_cases.portal
reader = portal_cases.reader


@pytest.fixture
def demonstration_patient(supervisor, female, mrn):
    # Set the immutable patient mark through the same recording path as the demo seed.
    patient_id = _record_patient(
        actor=supervisor,
        sex=female.pk,
        family_name="ZzQuartz",
        given_names="QqCedar",
        other_names="ZzFormerQuartz",
        birth_date=date(1984, 7, 18),
        address_line1="Example Road Unit Zz17",
        phone="5550127",
        identifiers=[(mrn.pk, "Example Identifier Office", "ZzRecord-219")],
        reason="Synthetic portal test patient.",
        demonstration=True,
        confirm_duplicates=False,
        confirmation="",
    )
    return Patient.objects.get(pk=patient_id)


@pytest.fixture
def undisclosed(demonstration_patient):
    return (
        demonstration_patient.number,
        demonstration_patient.other_names,
        demonstration_patient.birth_date.isoformat(),
        demonstration_patient.address_line1,
        demonstration_patient.phone,
        "ZzRecord-219",
    )


def response_reads(response):
    return list(
        AccessRecord.objects.filter(request_ref=response["X-Request-ID"])
        .order_by("pk")
        .values_list("account_id", "capacity", "kind", "object_type", "object_id")
    )


def name_read(reader, case):
    return (
        reader.pk,
        AccessCapacity.CLIENT,
        AccessKind.REVEALED,
        "patients.patient",
        str(case.patient_id),
    )


@pytest.mark.parametrize("on_hold", [False, True], ids=["received", "held"])
def test_portal_projects_only_current_patient_name_and_demonstration_mark(
    portal,
    reader,
    clinic,
    clinic_site,
    other_clinic,
    accessioner,
    accession_args,
    demonstration_patient,
    undisclosed,
    patient,
    supervisor,
    on_hold,
):
    other_site = ClientSite.objects.create(client=clinic, code="SOUTH", name="South office")
    allowed = accession_case(
        actor=accessioner, **accession_args(site=clinic_site, patient=demonstration_patient)
    )
    reason_label = "Specimen label needs confirmation"
    hold_note = "Internal projection note about specimen intake."
    if on_hold:
        reason = create_reason(actor=supervisor, code="PORTAL_CHECK", name=reason_label)
        raised(accessioner, allowed, reason, note=hold_note)
    wrong_site = accession_case(actor=accessioner, **accession_args(site=other_site))
    foreign = accession_case(actor=accessioner, **accession_args(client=other_clinic))
    grant = reader.portal_access
    grant.whole_organization = False
    grant.save(update_fields=["whole_organization"])
    grant.sites.add(clinic_site)

    summary = home(portal)
    progress = figures(summary)["cases-in-progress"]
    assert (progress["count"], progress["demonstration"]) == (1, 0)
    for value in (demonstration_patient.family_name, reason_label, hold_note):
        assert value.encode() not in summary.content
    assert not response_reads(summary)

    listing = portal.get(progress["url"])
    assert numbers(listing) == [allowed.number]
    opened = portal.get(detail(allowed))
    assert opened.status_code == 200
    assert "no-store" in opened["Cache-Control"]
    for response, row in (
        (listing, listing.context["page_obj"][0]),
        (opened, opened.context["case"]),
    ):
        assert row.patient_name == "ZzQuartz, QqCedar"
        assert row.patient_is_demonstration is True and row.is_demonstration is False
        assert row.report_kind == ""
        assert set(vars(row)) == {
            "pk",
            "number",
            "is_demonstration",
            "patient_name",
            "patient_is_demonstration",
            "reference",
            "collected_on",
            "status",
            "tone",
            "hold_reasons",
            "current",
            "report_kind",
            "signed_at",
            "signed_display",
        }
        assert (
            row.patient_name.encode() in response.content
            and b">Demonstration</span>" in response.content
        )
        assert row.hold_reasons == ((reason_label,) if on_hold else ())
        assert row.status == ("On hold" if on_hold else "Received")
        assert (reason_label.encode() in response.content) is on_hold
        assert all(value.encode() not in response.content for value in (*undisclosed, hold_note))
    assert response_reads(listing) == [name_read(reader, allowed)]
    assert response_reads(opened) == [
        name_read(reader, allowed),
        (reader.pk, AccessCapacity.CLIENT, AccessKind.RECORD, "cases.case", str(allowed.pk)),
    ]

    for denied in (wrong_site, foreign):
        response = portal.get(detail(denied))
        assert response.status_code == 404
        assert patient.family_name.encode() not in response.content
        assert not response_reads(response)
    filtered = portal.post(cases(), {"q": patient.family_name})
    assert numbers(filtered) == []
    assert patient.family_name.encode() not in filtered.content
    assert not response_reads(filtered)

    # Whole-organization access now includes the case at the other site. The separate
    # ordering organization stays outside the grant even for the very same patient name.
    grant.whole_organization = True
    grant.save(update_fields=["whole_organization"])
    filtered = portal.post(cases(), {"q": patient.family_name})
    assert numbers(filtered) == [wrong_site.number]
    assert foreign.number.encode() not in filtered.content
    assert response_reads(filtered) == [name_read(reader, wrong_site)]
    refused = portal.get(detail(foreign))
    assert refused.status_code == 404 and not response_reads(refused)

    grant.ends_at = timezone.now() - timedelta(days=1)
    grant.save(update_fields=["ends_at"])
    assert home(portal).context["work"] is None
    filtered = portal.post(cases(), {"q": demonstration_patient.given_names})
    refused = portal.get(detail(allowed))
    assert numbers(filtered) == [] and refused.status_code == 404
    for response in (filtered, refused):
        for value in (demonstration_patient.given_names, reason_label, hold_note):
            assert value.encode() not in response.content
        assert not response_reads(response)


@pytest.mark.parametrize("queue", ["", UNOPENED, ADDENDUM_OR_AMENDED])
def test_portal_queues_search_and_sort_only_displayed_patient_names(
    portal,
    reader,
    clinic_site,
    accessioner,
    accession_args,
    supervisor,
    female,
    demonstration_patient,
    undisclosed,
    assistant,
    signer,
    renderer,
    lab,
    queue,
):
    # The name order differs from receipt order, even when the family names tie.
    ordered = []
    for person in (
        demonstration_patient,
        create_patient(
            actor=supervisor, sex=female, family_name="AaQuartz", given_names="QqYarrow"
        ),
        create_patient(actor=supervisor, sex=female, family_name="ZzQuartz", given_names="QqAster"),
    ):
        item = accession_case(
            actor=accessioner, **accession_args(patient=person.pk, site=clinic_site)
        )
        version = second_report(item, assistant, supervisor, signer)
        if queue == ADDENDUM_OR_AMENDED:
            version = addendum(signer, item, version)
        ordered.append((item, version))
    cedar, yarrow, aster = ordered
    grant = reader.portal_access
    grant.whole_organization = False
    grant.save(update_fields=["whole_organization"])
    grant.sites.add(clinic_site)

    for sort, expected in (
        ("patient", (yarrow, aster, cedar)),
        ("-patient", (cedar, aster, yarrow)),
    ):
        response = portal.post(cases(), {"queue": queue, "q": "quar", "sort": sort})
        assert numbers(response) == [item.number for item, _ in expected]
        assert [row.current for row in response.context["page_obj"]] == [
            v.number for _, v in expected
        ]
        assert response_reads(response) == [name_read(reader, item) for item, _ in expected]
    response = portal.post(cases(), {"queue": queue, "q": "qqCe, ZZqUA"})
    assert numbers(response) == [cedar[0].number]
    row = response.context["page_obj"][0]
    assert (row.patient_name, row.patient_is_demonstration) == ("ZzQuartz, QqCedar", True)
    assert row.hold_reasons == ()
    assert all(value.encode() not in response.content for value in undisclosed)
    assert response_reads(response) == [name_read(reader, cedar[0])]
    for value in (*undisclosed, "ZZqUA unknown"):
        refused = portal.post(cases(), {"queue": queue, "q": value})
        assert numbers(refused) == [] and refused.context["q"] == ""
        assert value.encode() not in refused.content
        assert not response_reads(refused)
    for field in ("patient__birth_date", "patient__other_names", "patient__is_demonstration"):
        refused = portal.post(cases(), {"queue": queue, "q": "quar", "sort": field})
        assert refused.context["page_obj"] is None and refused.context["q"] == ""
        assert b"quar" not in refused.content and not response_reads(refused)

    clinic_site.is_active = False
    clinic_site.save(update_fields=["is_active"])
    response = portal.post(cases(), {"queue": queue, "q": "ZzQuartz", "sort": "patient"})
    assert numbers(response) == [] and response.context["q"] == ""
    assert b"ZzQuartz" not in response.content and not response_reads(response)


def test_portal_case_filter_delivers_only_validation_messages(portal, case):
    refused = "ZzRejectedValue"
    response = portal.post(cases(), {"queue": refused, "q": refused * 20, "sort": refused})
    assert response.status_code == 200 and response.context["page_obj"] is None
    assert response.context["q"] == ""
    assert refused.encode() not in response.content and case.number.encode() not in response.content
    errors = response.context["filter_form"]["errors"].as_data()
    assert set(errors) == {"queue", "q", "sort"}
    assert [error.code for error in errors["queue"]] == ["invalid_choice"]
    assert [error.code for error in errors["q"]] == ["max_length"]
    for items in errors.values():
        for error in items:
            assert error.params is None and refused not in error.message
    assert "200 characters" in errors["q"][0].message
    assert not response_reads(response)

    name = case.patient.given_names
    valid = portal.post(cases(), {"q": name, "sort": "patient"})
    assert numbers(valid) == [case.number]
    assert valid.context["q"] == name and not valid.context["filter_form"]["errors"]
