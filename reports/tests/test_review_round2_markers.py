"""Neighbours of review round 2's SO07: every source of a printed value is named in the sign
page's claim by a marker that only moves forward, so a change made and undone is still a change,
and nothing that leaves the printed values alone (a sign-in, a page read) moves it. Synthetic data
only."""

import pytest
from django.test import Client
from django.urls import reverse

from cases.tests.conftest import PASSWORD
from patients.services import add_identifier, set_identifier_status
from reports import content, seen
from reports.tests.conftest import seen_by

pytestmark = pytest.mark.django_db


def test_every_identifier_is_named_active_or_not(drafted, supervisor, mrn):
    made = add_identifier(
        actor=supervisor, patient_id=drafted.patient_id, scheme=mrn.pk, issuer="", value="SYN-1"
    )
    set_identifier_status(
        actor=supervisor,
        identifier_id=made.pk,
        expected_revision=made.revision,
        is_active=False,
        reason="Synthetic reconciliation.",
    )
    named = content.directory_revisions(drafted.pk)["identifiers"]
    assert [made.pk, made.revision + 1] in named


def test_the_signer_marker_counts_only_the_history_that_can_change_the_name(signer, make_user):
    from core.audit import record_event

    before = content.signer_marker(signer.pk)
    admin = make_user("synthetic-account-admin", "admin")
    record_event(actor=admin, action="account.password_changed", obj=signer, after={})
    assert content.signer_marker(signer.pk) == before
    record_event(actor=admin, action="account.updated", obj=signer, after={})
    assert content.signer_marker(signer.pk) == before + 1


def test_a_sign_in_and_a_page_read_leave_the_claim_as_it_was(drafted, signer):
    shown = seen_by(signer, drafted)
    browser = Client()
    response = browser.post(
        reverse("account_login"), {"login": signer.username, "password": PASSWORD}
    )
    assert response.status_code == 302
    browser.get(reverse("reports:sign", args=[drafted.pk]))
    assert seen.read(seen_by(signer, drafted)) == seen.read(shown)


def test_the_claim_is_the_same_reading_twice(drafted, signer):
    assert seen_by(signer, drafted) == seen_by(signer, drafted)
