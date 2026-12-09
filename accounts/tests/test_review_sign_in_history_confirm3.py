"""Operator guidance for historical refusals and failures involving overlapping account names.

Adopted from the third confirmation of review round 1
(.local/review-history/sign-in-history-round-1-confirmation-3.md; the original file is kept beside
it)."""

from pathlib import Path

import pytest
from django.urls import reverse

from accounts import signin_history
from accounts.models import SignInEvent, SignInFactor
from accounts.tests.test_sign_in_history import sign_in

pytestmark = pytest.mark.django_db
OPERATIONS = Path(__file__).resolve().parents[2] / "docs/operations.md"


def test_operations_scopes_the_ambiguous_name_exception_to_signin(client, make_user):
    person = make_user("confirm3-reader@example.invalid")
    other = make_user("confirm3-other")
    other.email = person.username
    other.save(update_fields=["email"])
    assert signin_history.account_named({"username": person.username}) is None

    wrong = "incorrect synthetic value"
    response = sign_in(client, person.username, wrong)
    assert response.status_code == 200 and response.context["form"].errors
    assert not SignInEvent.objects.filter(user__in=[person, other]).exists()

    client.force_login(person)
    response = client.post(reverse("account_reauthenticate"), {"password": wrong})
    assert response.context["form"].has_error("password", code="incorrect_password")
    failure = SignInEvent.objects.get(kind=SignInEvent.Kind.REAUTHENTICATION_FAILED)
    assert (failure.user_id, failure.factor) == (person.pk, SignInFactor.PASSWORD)
    assert not SignInEvent.objects.filter(user=other).exists()

    guide = " ".join(OPERATIONS.read_text().split())
    assert (
        "A wrong password or code that is checked adds one entry to the history of the account "
        "it is recorded for (a wrong password whose name matches no account, or several, adds "
        "none): at sign-in the failed sign-in limit" not in guide
    ), "The name-matching exception applies at sign-in. A rejected re-authentication is recorded."
