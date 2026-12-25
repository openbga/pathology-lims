"""A session started at the laboratory's provider (accounts.single_sign_on) proves the person
there, not here: signing a report still asks for the account's own password, and the provider's
sign-in is not the confirmation asked for before patient information is revealed. Synthetic data
only."""

import pytest
from django.urls import reverse

from accounts.models import AccountSession, SignInFactor, SingleSignOnLink
from accounts.tests import conftest as sign_on
from accounts.tests.conftest import SSO_SUBJECT
from accounts.tests.test_single_sign_on import sign_in, signed_in_as
from core.models import RevealConfirmationRule
from reports.models import ReportVersion
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import nothing_signed, sign
from reports.tests.test_pages import WRONG, html, no_patient_value, post, version_url

pytestmark = [pytest.mark.django_db, pytest.mark.confirmation]

# The local provider the account tests run, as a fixture here.
identity_provider = sign_on.provider


@pytest.fixture(autouse=True)
def ready(fresh_limits, renderer):
    """The sign-in limits start afresh, and the report can be rendered."""


def through_provider(client, identity_provider, user):
    """Sign `user` in at the provider, through a link the account already has."""
    SingleSignOnLink.objects.create(user=user, issuer=identity_provider.issuer, subject=SSO_SUBJECT)
    assert sign_in(client).status_code == 302
    assert signed_in_as(client) == str(user.pk)
    assert AccountSession.objects.get(user=user).factor == SignInFactor.SINGLE_SIGN_ON


@pytest.mark.parametrize(
    ("password", "message"),
    [("", "Enter your password to sign out this case."), (WRONG, "Incorrect password.")],
)
def test_signing_from_a_provider_session_still_asks_for_the_password(
    client,
    identity_provider,
    signer,
    drafted,
    password,
    message,
):
    through_provider(client, identity_provider, signer)
    assert message in html(post(client, drafted, password=password))
    assert nothing_signed()
    assert post(client, drafted).status_code == 302
    assert ReportVersion.objects.get().number.startswith(drafted.number)


def test_the_provider_sign_in_does_not_confirm_a_reveal(
    client,
    identity_provider,
    signer,
    make_user,
    drafted,
    identified,
):
    version = sign(signer, drafted)
    holder = make_user("provider-holder", "supervisor", grant=True)
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    through_provider(client, identity_provider, holder)
    text = html(client.get(version_url(version.number)))
    assert reverse("account-confirm-reveal") in text
    assert no_patient_value(text)
