"""Identifier schemes for patients on the laboratory's Identifier schemes pages (clients): a
supervisor adds one for patients, it is listed and filtered as such, and each kind of identifier
form offers only its own kind's schemes."""

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from accounts.models import User
from clients.clinician_forms import IdentifierForm as ClinicianIdentifierForm
from clients.clinicians import create_scheme
from clients.models import IdentifierScheme
from core.models import AuditEvent
from patients.forms import IdentifierForm as PatientIdentifierForm

PASSWORD = "test-password-729!"
PATIENT = IdentifierScheme.Kind.PATIENT
CLINICIAN = IdentifierScheme.Kind.CLINICIAN


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


def user(name, *roles):
    account = User.objects.create_user(name, f"{name}@example.invalid", PASSWORD)
    for role in roles:
        account.groups.add(Group.objects.get_or_create(name=role)[0])
    return account


@pytest.mark.django_db
def test_a_supervisor_adds_a_patient_scheme_through_the_page(client):
    client.force_login(user("scheme-keeper", "supervisor"))
    saved = client.post(
        reverse("clinicians:scheme-create"),
        {"name": "Example record number", "code": "exr", "kind": "patient"},
    )
    assert saved.status_code == 302
    scheme = IdentifierScheme.objects.get(code="EXR")
    assert scheme.kind == PATIENT
    event = AuditEvent.objects.get(action="identifier_scheme.created")
    assert event.after["kind"] == "patient"
    # The same code may name a clinician scheme: codes and names are unique per kind.
    assert (
        client.post(
            reverse("clinicians:scheme-create"),
            {"name": "Example record number", "code": "EXR", "kind": "clinician"},
        ).status_code
        == 302
    )
    assert IdentifierScheme.objects.filter(code="EXR").count() == 2


@pytest.mark.django_db
def test_the_list_shows_whom_each_scheme_is_for_and_filters_by_it(client):
    IdentifierScheme.objects.create(kind=PATIENT, code="MRN", name="Medical record number")
    IdentifierScheme.objects.create(kind=CLINICIAN, code="NPN", name="National provider number")
    client.force_login(user("scheme-reader", "histotechnologist"))
    page = rows(client.get(reverse("clinicians:scheme-list")))
    assert "Medical record number" in page and "National provider number" in page
    assert "<td>Patients</td>" in page and "<td>Clinicians</td>" in page
    body = rows(client.get(reverse("clinicians:scheme-list"), {"kind": "patient"}))
    assert "Medical record number" in body and "National provider number" not in body


def rows(response):
    """The list's table body, apart from the page's help."""
    page = response.content.decode()
    return page[page.index("<tbody>") : page.index("</tbody>")]


@pytest.mark.django_db
def test_a_patient_scheme_is_edited_and_retired_like_any_other(client):
    scheme = IdentifierScheme.objects.create(kind=PATIENT, code="MRN", name="Medical record number")
    client.force_login(user("scheme-editor", "supervisor"))
    url = reverse("clinicians:scheme-edit", args=[scheme.pk])
    page = client.get(url).content.decode()
    assert "used for patients" in page
    saved = client.post(
        url,
        {
            "name": "Medical record number",
            "description": "Retired for the test.",
            "expected_revision": scheme.revision,
            "reason": "No longer used",
        },
    )
    assert saved.status_code == 302
    scheme.refresh_from_db()
    assert not scheme.is_active and scheme.kind == PATIENT


@pytest.mark.django_db
def test_only_a_supervisor_adds_a_scheme_and_the_kind_is_checked():
    with pytest.raises(PermissionDenied):
        create_scheme(actor=user("not-keeper", "client_services"), code="X", name="X", kind=PATIENT)
    supervisor = user("keeper", "supervisor")
    with pytest.raises(ValidationError):
        create_scheme(actor=supervisor, code="X", name="X", kind="other")
    assert create_scheme(actor=supervisor, code="X", name="X", kind=PATIENT).kind == PATIENT
    assert create_scheme(actor=supervisor, code="Y", name="Y").kind == CLINICIAN


@pytest.mark.django_db
def test_each_identifier_form_offers_only_its_own_kind():
    patient = IdentifierScheme.objects.create(
        kind=PATIENT, code="MRN", name="Medical record number"
    )
    clinician = IdentifierScheme.objects.create(kind=CLINICIAN, code="NPN", name="Provider number")
    assert list(PatientIdentifierForm().fields["scheme"].queryset) == [patient]
    offered = ClinicianIdentifierForm().fields["scheme"].queryset
    assert clinician in offered and patient not in offered
