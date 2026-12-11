"""Ordinary synthetic acceptance checks for the new routes and their shared readers."""

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse

from accounts.roles import PATIENT_CAPABILITY, ROLES
from cases.models import Case
from cases.services import accession_case
from cases.tests.conftest import PASSWORD
from clients.models import PortalAccess
from core.models import AccessRecord, RevealConfirmationRule
from emergency.models import EmergencySettings, EmergencyUse
from emergency.tests.conftest import name_reveal
from emergency.tests.test_pages import file_url, reveal_urls, settings_data
from histology.services import add_photographs, gross_part
from histology.tests.test_services import photo
from patients.services import create_patient


@pytest.fixture
def case_with_file(accessioner, accession_args):
    from attachments.inspection import inspect_bytes

    return accession_case(
        actor=accessioner,
        files=[inspect_bytes("exercise.txt", b"Practice scan.")],
        **accession_args(),
    )


@pytest.mark.confirmation
def test_fresh_confirmation_for_admin_and_emergency_user(
    client, reviewer, user_with_emergency, lab_settings, a_case
):
    client.force_login(reviewer)
    settings_page = reverse("emergency:settings")
    assert client.post(settings_page, settings_data()).status_code == 200
    assert EmergencySettings.objects.get().revision == 1
    assert client.post(settings_page, settings_data(confirm_password=PASSWORD)).status_code == 302
    row = EmergencySettings.objects.get()
    assert row.revision == 2
    client.logout()
    client.force_login(user_with_emergency)
    url = reverse("emergency:start", args=[a_case.pk])
    fields = {
        "settings_revision": row.revision,
        "reason": row.reasons[0],
        "explanation": "This practice call needs an answer.",
    }
    assert client.post(url, fields).status_code == 200
    assert not EmergencyUse.objects.exists()
    assert client.post(url, {**fields, "confirm_password": PASSWORD}).status_code == 302
    assert EmergencyUse.objects.get().user_id == user_with_emergency.pk


@pytest.mark.confirmation
def test_the_confirmation_window_carries_between_cases_in_the_same_signin(
    client, settings, user_with_emergency, lab_settings, a_case, other_case
):
    client.force_login(user_with_emergency)
    fields = {
        "settings_revision": 1,
        "reason": lab_settings.reasons[0],
        "explanation": "Two practice requests need review.",
    }
    first = reverse("emergency:start", args=[a_case.pk])
    second = reverse("emergency:start", args=[other_case.pk])
    assert client.post(first, {**fields, "confirm_password": PASSWORD}).status_code == 302
    assert client.post(second, fields).status_code == 302
    assert EmergencyUse.objects.filter(user=user_with_emergency).count() == 2
    past_use = EmergencyUse.objects.get(case_id=a_case.pk)
    assert client.post(reverse("emergency:end", args=[past_use.pk])).status_code == 302
    settings.ACCOUNT_REAUTHENTICATION_TIMEOUT = 0
    assert client.post(first, fields).status_code == 200
    assert EmergencyUse.objects.filter(user=user_with_emergency).count() == 2


@pytest.mark.confirmation
def test_new_session_first_reveal_requires_confirmation(
    client, user_with_emergency, case_with_file, make_use
):
    use = make_use(user_with_emergency, case_with_file)
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    client.force_login(user_with_emergency)
    urls = reveal_urls(case_with_file) + [("file", "get", file_url(case_with_file))]
    for label, method, url in urls:
        response = getattr(client, method)(url)
        assert response.status_code == 302 and response.url.startswith(
            reverse("account-confirm-reveal")
        ), label
    assert not AccessRecord.objects.filter(emergency_use_id=use.pk).exists()
    assert (
        client.post(reverse("account-confirm-reveal"), {"confirm_password": PASSWORD}).status_code
        == 302
    )
    for label, method, url in urls:
        assert getattr(client, method)(url).status_code == 200, label
    assert AccessRecord.objects.filter(emergency_use_id=use.pk).count() == len(urls)


@pytest.mark.parametrize("audience", ["organization", "site", "roleless-superuser", "inactive"])
def test_direct_pages_have_no_emergency_data_for_other_audiences(
    client, audience, make_user, clinic, clinic_site, a_case, make_use, user_with_emergency
):
    use = make_use(user_with_emergency, a_case)
    if audience in ("organization", "site"):
        user = make_user("synthetic-portal", client=clinic)
        scope = PortalAccess.objects.create(
            user=user, client=clinic, whole_organization=audience == "organization"
        )
        if audience == "site":
            scope.sites.add(clinic_site)
    elif audience == "inactive":
        user = make_user("inactive-staff", "admin", is_active=False)
    else:
        user = make_user("console-only", is_staff=True, is_superuser=True)
    client.force_login(user)
    pages = [
        reverse("emergency:list"),
        reverse("emergency:settings"),
        reverse("emergency:start", args=[a_case.pk]),
        reverse("emergency:use", args=[use.pk]),
        reverse("emergency:end", args=[use.pk]),
        reverse("security-settings"),
        reverse("cases:detail", args=[a_case.pk]),
        name_reveal(a_case),
    ]
    for url in pages:
        for method in ("get", "post"):
            response = getattr(client, method)(url)
            assert response.status_code in {302, 403, 404, 405}, (url, method)
            if response.wsgi_request.user.is_authenticated:
                assert "no-store" in response.get("Cache-Control", "")
    assert not AccessRecord.objects.filter(emergency_use_id=use.pk).exists()


@pytest.mark.parametrize("role", ROLES)
def test_explicit_emergency_grant_starts_a_use_for_each_role(
    role, client, make_user, grant_emergency, a_case, lab_settings
):
    actor = grant_emergency(make_user("synthetic-holder", role))
    client.force_login(actor)
    url = reverse("emergency:start", args=[a_case.pk])
    assert client.get(url).context["form"] is not None
    response = client.post(
        url,
        {
            "settings_revision": 1,
            "reason": lab_settings.reasons[0],
            "explanation": "Time-sensitive exercise.",
        },
    )
    assert response.status_code == 302
    assert EmergencyUse.objects.get().user_id == actor.pk


def test_case_scoping_and_gross_photographs(
    client, make_use, user_with_emergency, a_case, accessioner, accession_args, female, supervisor
):
    use = make_use(user_with_emergency, a_case)
    other_patient = create_patient(actor=supervisor, family_name="Synthetic other", sex=female)
    other_case = accession_case(actor=accessioner, **accession_args(patient=other_patient.pk))
    part = Case.objects.get(pk=a_case.pk).parts.first()
    gross_part(
        actor=supervisor,
        case_id=a_case.pk,
        part_id=part.pk,
        description="Synthetic sample.",
        submission="entire",
        tissue_kept=False,
        blocks=["Synthetic block"],
    )
    (attachment,) = add_photographs(
        actor=supervisor, case_id=a_case.pk, part_id=part.pk, files=[photo("exercise.png")]
    )
    client.force_login(user_with_emergency)
    other_name = reverse("patients:reveal", args=[other_patient.pk, "name"])
    assert client.post(other_name + f"?case={a_case.pk}").status_code == 404
    assert client.post(name_reveal(other_case)).status_code == 403
    assert client.post(other_name + "?case=999999").status_code == 403
    grossing = client.get(reverse("histology:case", args=[a_case.pk]))
    assert grossing.status_code == 200 and "grossing-patient-name" not in grossing.content.decode()
    assert client.get(reverse("attachments:download", args=[attachment.pk])).status_code == 404
    assert not AccessRecord.objects.filter(emergency_use_id=use.pk).exists()


def test_a_person_can_finish_their_existing_use_after_a_routine_grant(
    client, make_use, user_with_emergency, a_case
):
    use = make_use(user_with_emergency, a_case)
    client.force_login(user_with_emergency)
    url = reverse("cases:detail", args=[a_case.pk])
    action = reverse("emergency:end", args=[use.pk])
    assert action in client.get(url).content.decode()
    user_with_emergency.user_permissions.add(
        Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")
    )
    assert action in client.get(url).content.decode()
