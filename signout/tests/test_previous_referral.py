"""The diagnosis editor reads current signed send-out wording under its existing access check."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import escape

from core.models import AccessKind, AccessRecord, RevealConfirmationRule
from referrals import sources
from referrals.tests.test_sources import NAME, NUMBER, action, intake
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import PASSWORD, sign
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.conftest import slide_case as slide_case
from reports.tests.conftest import viewer_signer as viewer_signer
from reports.tests.test_referral_release import correct, issue
from reports.tests.test_referral_release import outside as outside
from reports.tests.test_referral_release import sent as sent
from signout.tests.test_previous_cases import editor as editor
from signout.tests.test_previous_cases import peers as peers

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]


@pytest.mark.confirmation
def test_earlier_case_shows_only_current_local_summary_and_version(
    sent, signer, viewer_signer, supervisor, editor, peers, client
):
    prior = sent.case
    current = peers(hours=0, ready=True)
    reader = editor(current)
    url = reverse("signout:diagnosis-new", args=[current.pk])
    previous = "First local example."
    revised = "Corrected <em>example</em> wording."
    withdrawn = "Example withdrawal explanation.\nKeep  the line break."
    source = sources.upload(**intake(supervisor, sent))
    issued = sign(signer, prior)
    added = issue(viewer_signer, prior, issued, source, text=previous)
    client.force_login(reader)

    response = client.get(url)
    assert response.status_code == 200
    assert response.context["previous_state"] == "shown"
    assert f"Local send-out summary · {added.number}" in response.content.decode()
    assert previous in response.content.decode()

    corrected = correct(viewer_signer, prior, added, summary=revised)
    text = client.get(url).content.decode()
    assert f"Local send-out summary · {corrected.number}" in text
    assert escape(revised) in text and revised not in text and previous not in text
    assert "<p>Outside report withdrawn</p>" not in text

    withdraw = action(supervisor, sent)
    sources.withdraw(**withdraw)
    signed_withdrawal = correct(viewer_signer, prior, corrected, summary=withdrawn)
    newest = amendment(
        signer, prior, signed_withdrawal, values=[("diagnosis:A", "Updated earlier wording.")]
    )

    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    client.logout()
    login = client.post(reverse("account_login"), {"login": reader.username, "password": PASSWORD})
    assert login.status_code == 302
    with CaptureQueriesContext(connection) as pending:
        response = client.get(url)
    assert response.context["previous_state"] == "confirm"
    assert '<h4 class="h6">Local send-out summary' not in response.content.decode()
    assert withdrawn not in response.content.decode()
    assert not any("jsonb_array_elements" in query["sql"] for query in pending)
    assert not AccessRecord.objects.filter(
        request_ref=response["X-Request-ID"], object_type="reports.reportversion"
    )

    confirm = reverse("account-confirm-reveal")
    confirmed = client.post(confirm, {"next": url, "confirm_password": PASSWORD})
    assert confirmed.url == url
    with CaptureQueriesContext(connection) as compared:
        response = client.get(url)
    text = response.content.decode()
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert f"Signed diagnosis · {newest.number}" in text
    assert f"Local send-out summary · {signed_withdrawal.number}" in text
    assert "Updated earlier wording." in text and withdrawn in text
    assert "<p>Outside report withdrawn</p>" in text
    for omitted in (previous, revised, escape(revised), NAME, NUMBER.strip(), withdraw["reason"]):
        assert omitted not in text
    assert f"Local send-out summary · {newest.number}" not in text
    assert f"Local send-out summary · {added.number}" not in text
    assert sent.laboratory_revision.name not in text

    projected = [query["sql"] for query in compared if "jsonb_array_elements" in query["sql"]]
    assert len(projected) == 1 and "corrected_in" in projected[0]
    for private_column in ("patient", "report_number", "locations", "recorder", "attachment"):
        assert f"'{private_column}'" not in projected[0]
    assert list(
        AccessRecord.objects.filter(
            request_ref=response["X-Request-ID"],
            account=reader,
            kind=AccessKind.RECORD,
            object_type="reports.reportversion",
        ).values_list("object_id", "patient_at_read_id")
    ) == [(str(newest.pk), prior.patient_id)]
