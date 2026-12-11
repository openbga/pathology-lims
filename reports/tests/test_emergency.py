"""Emergency access and report versions (reports.selectors, the module docstring): a use of
emergency access in force on the case opens what the case's own page offers (the patient's name,
the clinical age, the container labels, the requisition files) and nothing else. A person with a
use in force and without Can view patient information sees a version's facts only, as any staff
role does: no content, no checksum, no PDF size and no download, and no access record is marked
with the use. Checked with the emergency app's own records (emergency.access, emergency.models).
Synthetic data only."""

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse

from accounts.roles import PATIENT_CAPABILITY
from core.models import AccessRecord
from emergency import access as emergency
from emergency.tests.conftest import grant_emergency, lab_settings, make_use  # noqa: F401
from reports import selectors
from reports.models import ReportFile, ReportVersion
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import IDENTIFIER_VALUE, sign

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]

PATIENT_VALUES = ("Zzcasefamily", "Qqcasegiven", IDENTIFIER_VALUE)


@pytest.fixture
def signed(signer, drafted, identified):
    return sign(signer, drafted)


@pytest.fixture
def in_emergency(make_user, grant_emergency, lab_settings, make_use, drafted):  # noqa: F811
    """A supervisor (a role that reads drafts and opens every case page) holding Can use emergency
    access, not Can view patient information, with a use in force on the case."""
    person = grant_emergency(make_user("emergency-supervisor", "supervisor"))
    use = make_use(person, drafted)
    assert emergency.use_in_force(person, drafted.pk) == use
    assert not selectors.may_read_content(person)
    return person


def text_of(response):
    return response.content.decode().replace("&#x27;", "'")


def no_patient_value(text):
    for value in PATIENT_VALUES:
        assert value not in text, value
    return True


def test_a_use_in_force_does_not_open_a_versions_content_or_pdf(in_emergency, signed):
    (facts,) = selectors.case_versions(in_emergency, signed.case_pk)
    assert (facts.content_sha256, facts.pdf_sha256, facts.size) == (None, None, None)
    assert selectors.version_facts(in_emergency, signed.number) == facts
    for read in (selectors.version_content, selectors.version_pdf, selectors.readable_version):
        with pytest.raises(selectors.PermissionDenied):
            read(in_emergency, signed.number)


def test_the_version_page_shows_the_facts_only_and_no_download(client, in_emergency, signed):
    client.force_login(in_emergency)
    response = client.get(reverse("reports:version", args=[signed.number]))
    assert response.status_code == 200
    text = text_of(response)
    assert signed.number in text and "Checksum recorded" in text
    assert reverse("reports:download", args=[signed.number]) not in text
    assert no_patient_value(text)
    version = ReportVersion.objects.get()
    for value in (version.content_sha256, ReportFile.objects.get().pdf_sha256):
        assert value not in text
    # Opening the page is recorded as any staff member's, and never as emergency access.
    record = AccessRecord.objects.get(object_type="reports.reportversion")
    assert (record.kind, record.emergency_use_id) == ("record", None)


def test_the_download_is_refused_and_recorded_nowhere(client, in_emergency, signed):
    client.force_login(in_emergency)
    response = client.get(reverse("reports:download", args=[signed.number]))
    assert response.status_code == 403
    assert not AccessRecord.objects.filter(object_type="reports.reportversion").exists()
    assert not AccessRecord.objects.filter(emergency_use_id__isnull=False).exists()


def test_the_sign_page_offers_no_reveal_under_a_use(client, in_emergency, drafted, identified):
    """The sign page is not the case's own page: a use opens nothing there."""
    client.force_login(in_emergency)
    response = client.get(reverse("reports:sign", args=[drafted.pk]))
    assert response.status_code == 200
    text = text_of(response)
    assert reverse("patients:reveal", args=[drafted.patient_id, "name"]) not in text
    assert reverse("cases:collection-age", args=[drafted.pk]) not in text
    assert no_patient_value(text)
    assert not AccessRecord.objects.filter(emergency_use_id__isnull=False).exists()


def test_the_capability_and_not_a_use_opens_the_content(client, in_emergency, signed):
    """The same person given Can view patient information reads the version: the capability
    decides, whatever use is in force."""
    in_emergency.user_permissions.add(
        Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")
    )
    client.force_login(in_emergency)
    response = client.get(reverse("reports:version", args=[signed.number]))
    assert "Zzcasefamily" in text_of(response)
    assert not AccessRecord.objects.filter(emergency_use_id__isnull=False).exists()
