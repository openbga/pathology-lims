"""The party shown on a form and the scope available to the current reader."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from cases.selectors import case_facts, part_rows
from cases.services import accession_case
from clients.models import ClinicianAffiliation
from consultations import selectors
from custody.models import Location, LocationKind

pytestmark = pytest.mark.django_db


def test_exact_site_then_whole_organization(
    accessioner,
    supervisor,
    referring_lab,
    referring_site,
    referring_pathologist,
    clinic,
    clinic_site,
):
    client = referring_lab.pk
    clinician = referring_pathologist.pk
    site = referring_site.pk
    whole = referring_pathologist.affiliations.get()
    specific = ClinicianAffiliation.objects.create(
        clinician=referring_pathologist, client=referring_lab, site=referring_site
    )
    assert list(selectors.referring_clients(accessioner)) == [referring_lab]
    assert list(selectors.referring_clinicians(accessioner, client, site)) == [
        referring_pathologist
    ]
    assert not selectors.referring_clinicians(accessioner, client, clinic_site.pk).exists()
    assert (
        selectors.source_party(accessioner, client, None, clinician)["affiliation_id"] == whole.pk
    )
    evidence = selectors.party_evidence(accessioner, client, site, clinician)
    assert selectors.read_party(accessioner, evidence) == {
        "client_id": client,
        "client_revision": 1,
        "site_id": site,
        "site_revision": 1,
        "clinician_id": clinician,
        "clinician_revision": 1,
        "affiliation_id": specific.pk,
        "affiliation_revision": 1,
    }
    with pytest.raises(ValidationError):
        selectors.read_party(supervisor, evidence)
    for invalid in (evidence + "invalid", None, {}):
        with pytest.raises(ValidationError):
            selectors.read_party(accessioner, invalid)
    ClinicianAffiliation.objects.filter(pk=specific.pk).update(is_active=False, revision=2)
    assert (
        selectors.source_party(accessioner, client, site, clinician)["affiliation_id"] == whole.pk
    )
    assert selectors.source_party(accessioner, clinic.pk, None, clinician) is None
    referring_site.is_active = False
    referring_site.save()
    assert selectors.source_party(accessioner, client, site, clinician) is None


def test_internal_active_location_revision_only(accessioner, receiving_location):
    location = receiving_location
    Location.objects.create(code="AWAY", name="External example", kind=LocationKind.EXTERNAL)
    offered = selectors.intake_locations(accessioner)
    first = offered.get()
    assert first.location_id == location.pk and first.revision == 1
    location.revision += 1
    location.name = "Second name"
    location.save()
    assert offered.get().revision == 2
    location.revision += 1
    location.is_active = False
    location.save()
    assert not offered.exists()


def test_ordinary_case_and_staff_scope(accessioner, billing, make_user, clinic, accession_args):
    case = accession_case(actor=accessioner, **accession_args())
    assert not case_facts(billing, case.pk).consultation_workflow
    assert part_rows(billing, case.pk)[0].containers == 1
    assert not selectors.is_consultation(billing, case.pk)
    assert selectors.latest_source(billing, case.pk) is None
    assert not selectors.receipt_lines(billing, case.pk, active=True).exists()
    assert selectors.intake_evidence(billing, case.pk) is None
    with pytest.raises(PermissionDenied):
        selectors.intake_locations(billing)
    with pytest.raises(PermissionDenied):
        selectors.correction_evidence(billing, case.pk)
    for user in (make_user("portal", client=clinic), make_user("without-role")):
        with pytest.raises(PermissionDenied):
            selectors.receipt_lines(user, case.pk)
        with pytest.raises(PermissionDenied):
            selectors.source_revisions(user, case.pk)
        with pytest.raises(PermissionDenied):
            selectors.referring_clients(user)
