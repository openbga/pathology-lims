"""Starting an emergency use from a session the laboratory's provider started
(accounts.single_sign_on) still asks for the account's own password. Synthetic data only."""

import pytest
from django.urls import reverse

from accounts.models import SingleSignOnLink
from accounts.tests import conftest as sign_on
from accounts.tests.test_single_sign_on import sign_in, signed_in_as
from emergency.models import EmergencyUse

from .test_pages import start_data

pytestmark = [pytest.mark.django_db, pytest.mark.confirmation]

# The local provider the account tests run, as a fixture here.
identity_provider = sign_on.provider


def test_a_provider_session_gives_the_password_to_start(
    client, identity_provider, user_with_emergency, lab_settings, a_case
):
    person = user_with_emergency
    SingleSignOnLink.objects.create(
        user=person, issuer=identity_provider.issuer, subject=sign_on.SSO_SUBJECT
    )
    sign_in(client)
    assert signed_in_as(client) == str(person.pk)
    address = reverse("emergency:start", args=[a_case.pk])
    for typed in ("", "wrong"):
        assert client.post(address, start_data(confirm_password=typed)).status_code == 200
        assert not EmergencyUse.objects.exists()
    assert client.post(address, start_data()).status_code == 302
    assert EmergencyUse.objects.get().user_id == person.pk
