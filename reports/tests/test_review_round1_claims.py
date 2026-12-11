"""Neighbours of review round 1's claim findings (SO02, SO06, SO07): everything the report prints is
read under the sign-out's locks and named by the page's claim; a directory record changed and
changed back still refuses the earlier page; the laboratory's address is required. Synthetic data
only."""

import json

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from cases.tests.conftest import PASSWORD
from clients.clinicians import update_clinician, update_scheme
from clients.services import update_client, update_site
from core import lab_profile
from core.models import Lab
from histology.tests.helpers import accession_case
from patients.models import PatientIdentifier
from patients.services import correct_identifier, update_patient
from reports import content, rules, seen
from reports.models import ReportVersion
from reports.selectors import preview_content, signing_blockers
from reports.tests.conftest import grant_sign_out, nothing_signed, part_ids, seen_by, sign
from signout.diagnosis import save_diagnosis
from signout.services import assign_case
from signout.tests.conftest import gross_all

REASON = "Synthetic directory correction."


@pytest.fixture
def directory_case(
    accessioner,
    accession_args,
    clinic_site,
    clinician,
    identified,
    punch,
    formalin,
    assistant,
    supervisor,
    signer,
    lab,
):
    """A one-part case of `identified` that names a site and an ordering clinician, ready for
    review, assigned to `signer` with its diagnosis."""
    case = accession_case(
        actor=accessioner,
        **accession_args(
            patient=identified,
            site=clinic_site,
            ordering_clinician=clinician,
            parts=[{"site_text": "Skin, back", "procedure": punch, "fixative": formalin}],
        ),
    )
    gross_all(assistant, case)
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
    save_diagnosis(actor=signer, case_id=case.pk, parts=part_ids(case), text="Dermatofibroma.")
    return case


def there_and_back(record, supervisor, make_user, case):
    """Change `record` of `case`'s report through its service and change it back."""
    admin = make_user("synthetic-profile-admin", "admin")
    if record == "patient":
        patient = case.patient
        for name in ("Zzchanged", patient.family_name):
            patient.refresh_from_db()
            update_patient(
                actor=supervisor,
                patient_id=patient.pk,
                expected_revision=patient.revision,
                reason=REASON,
                family_name=name,
            )
    elif record == "identifier":
        original = PatientIdentifier.objects.get(patient=case.patient, is_active=True).issuer
        for issuer in ("Changed issuer", original):
            # A correction replaces the identifier: the active one is read again each time.
            found = PatientIdentifier.objects.get(patient=case.patient, is_active=True)
            correct_identifier(
                actor=supervisor,
                identifier_id=found.pk,
                expected_revision=found.revision,
                value=found.value,
                issuer=issuer,
                reason=REASON,
            )
    elif record == "scheme":
        scheme = PatientIdentifier.objects.get(patient=case.patient, is_active=True).scheme
        for name in ("Changed scheme", scheme.name):
            scheme.refresh_from_db()
            update_scheme(
                actor=supervisor,
                scheme_id=scheme.pk,
                expected_revision=scheme.revision,
                reason=REASON,
                name=name,
            )
    elif record == "client":
        client = case.client
        for name in ("Changed Clinic", client.name):
            client.refresh_from_db()
            update_client(
                actor=supervisor,
                client_id=client.pk,
                expected_revision=client.revision,
                reason=REASON,
                name=name,
            )
    elif record == "site":
        site = case.site
        for name in ("Changed office", site.name):
            site.refresh_from_db()
            update_site(
                actor=supervisor,
                site_id=site.pk,
                expected_revision=site.revision,
                reason=REASON,
                name=name,
            )
    elif record == "clinician":
        clinician = case.ordering_clinician
        for credentials in ("PhD", clinician.credentials):
            clinician.refresh_from_db()
            update_clinician(
                actor=supervisor,
                clinician_id=clinician.pk,
                expected_revision=clinician.revision,
                reason=REASON,
                credentials=credentials,
            )
    else:
        line = Lab.objects.get().address_line1
        for value in ("2 Changed Street", line):
            lab_profile.save_identity(actor=admin, values={"address_line1": value})


RECORDS = ["patient", "identifier", "scheme", "client", "site", "clinician", "laboratory"]


@pytest.mark.django_db
@pytest.mark.parametrize("record", RECORDS)
def test_a_record_changed_and_changed_back_refuses_the_earlier_page(
    record, directory_case, signer, supervisor, make_user, renderer
):
    case = directory_case
    shown = seen_by(signer, case)
    there_and_back(record, supervisor, make_user, case)
    now = seen_by(signer, case)
    assert seen.read(shown).content == seen.read(now).content  # the same text again
    assert seen.read(shown).differences(seen.read(now)) == ["sources"]
    with pytest.raises(ValidationError) as refused:
        sign(signer, case, seen=shown)
    assert refused.value.code == "changed" and nothing_signed()
    assert sign(signer, case, seen=now).number == f"{case.number}-R1"


@pytest.mark.django_db
def test_the_redrawn_page_names_a_record_changed_back(
    client, directory_case, signer, supervisor, make_user
):
    shown = seen_by(signer, directory_case)
    there_and_back("client", supervisor, make_user, directory_case)
    client.force_login(signer)
    response = client.post(
        reverse("reports:sign", args=[directory_case.pk]),
        {"seen": shown, "confirm_password": PASSWORD},
    )
    assert response.status_code == 200 and nothing_signed()
    assert "A record the report names changed, even if it was changed back" in (
        response.content.decode().replace("&#x27;", "'")
    )


@pytest.mark.django_db
def test_the_signer_name_is_read_under_the_locks_and_printed_as_shown(signer, drafted, renderer):
    signer.first_name, signer.last_name = "Ira", "Synthetic"
    signer.save(update_fields=["first_name", "last_name"])
    shown = seen_by(signer, drafted)
    signer.last_name = "Example"
    signer.save(update_fields=["last_name"])
    with pytest.raises(ValidationError) as refused:
        sign(signer, drafted, seen=shown)
    assert refused.value.code == "changed" and nothing_signed()
    assert seen.read(shown).differences(seen.read(seen_by(signer, drafted))) == ["signer"]
    version = ReportVersion.objects.with_content().get(pk=sign(signer, drafted).pk)
    assert json.loads(version.content)["signature"]["signer"]["name"] == "Ira Example"
    assert version.signoff.signer_name == "Ira Example"


@pytest.mark.django_db
def test_the_claim_carries_no_name_and_no_revision_in_the_clear(directory_case, signer):
    signer.first_name, signer.last_name = "Ira", "Zzsignername"
    signer.save(update_fields=["first_name", "last_name"])
    claim = seen_by(signer, directory_case)
    assert "Zzsignername" not in claim
    read = seen.read(claim)
    assert len(read.sources) == len(read.signer) == 64


@pytest.mark.django_db
def test_the_laboratory_profile_is_read_by_its_row_version(lab, make_user):
    before = content.laboratory_version()
    admin = make_user("synthetic-profile-admin", "admin")
    lab_profile.save_identity(actor=admin, values={"address_line1": lab.address_line1})
    assert content.laboratory_version() == before  # no change, no write
    lab_profile.save_identity(actor=admin, values={"city": "Changed"})
    assert content.laboratory_version() != before


@pytest.mark.django_db
@pytest.mark.parametrize("blank", ["address", "profile"])
def test_a_report_needs_the_laboratory_and_its_address(blank, client, signer, drafted, lab):
    if blank == "profile":
        lab.delete()
        message = rules.NO_LABORATORY
    else:
        Lab.objects.filter(pk=1).update(
            address_line1="", address_line2="", city="", region="", postal_code="", country=""
        )
        message = rules.NO_ADDRESS
    assert message in preview_content(signer, drafted.pk).blockers
    assert message in signing_blockers(signer, drafted.pk)
    with pytest.raises(ValidationError) as refused:
        sign(signer, drafted, seen=seen_by(signer, drafted) or "x")
    assert message in refused.value.messages and nothing_signed()
    client.force_login(signer)
    page = client.get(reverse("reports:sign", args=[drafted.pk]))
    assert message in page.content.decode().replace("&#x27;", "'")
    assert "confirm_password" not in page.content.decode()
    case_page = client.get(reverse("signout:case", args=[drafted.pk]))
    assert reverse("reports:sign", args=[drafted.pk]) not in case_page.content.decode()


@pytest.mark.django_db
def test_the_address_alone_is_enough(signer, drafted, lab, renderer):
    Lab.objects.filter(pk=1).update(address_line1="", address_line2="", region="", country="")
    assert Lab.objects.get().address_lines == ["Exampleton EX1 2PL"]
    assert sign(signer, drafted).number == f"{drafted.number}-R1"


@pytest.mark.django_db
def test_a_colleague_signer_is_told_the_same_laboratory_rule(make_user, drafted, lab):
    colleague = grant_sign_out(make_user("colleague-lab", "pathologist"))
    Lab.objects.filter(pk=1).update(address_line1="", city="", region="", postal_code="")
    Lab.objects.filter(pk=1).update(country="")
    assert rules.NO_ADDRESS in preview_content(colleague, drafted.pk).blockers
