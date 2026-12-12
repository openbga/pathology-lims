"""The staff reviews disclose each issue's log and protect its confirmation."""

import json
from datetime import timedelta

import pytest
from django.urls import reverse

from accounts.roles import SIGN_OUT_CAPABILITY
from core.lab_profile import save_call_log_placement
from core.models import AccessRecord, CallLogPlacement
from core.pdf import UnprintableText
from reports import amendments, calls, services
from reports.models import PRINTED_CALL_LOG, AmendmentRevision, ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import IDENTIFIER_VALUE, PASSWORD, sign
from reports.tests.test_addendum_staff import claim as addendum_claim
from reports.tests.test_addendum_staff import confirm as confirm_addendum
from reports.tests.test_addendum_staff import preview as review_addendum
from reports.tests.test_amendment_contacts import person
from reports.tests.test_amendment_staff import address, confirm, entries, evidence, opening, review
from reports.tests.test_call_history import recording, voiding
from signout.tests.test_review_diagnosis_round1_interface import descendants, main

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

AFTER = CallLogPlacement.AFTER_DIAGNOSES
BEFORE = CallLogPlacement.BEFORE_SIGNATURE
WORDING = "Demonstration conversation about part A."
UPDATED = "Corrected demonstration conversation about part A."
SITE = "Demonstration corrected site."
WARNING = "Authorized report recipients will see the printed names and what was communicated."


@pytest.fixture
def placement(make_user, lab):
    admin = make_user("example-print-admin", "admin")

    def apply(value):
        return save_call_log_placement(
            actor=admin, placement=value, reason="Change the synthetic report print placement."
        )

    return apply


@pytest.fixture
def call(signer, drafted, placement, identified):
    placement(AFTER)
    recipient = person(drafted.client, "Demonstration Laboratory Liaison")
    return calls.record_call(**recording(signer, drafted, recipient, message=WORDING))


def hidden(response):
    return {
        attrs["name"]: attrs.get("value", "")
        for field in descendants(main(response), "input")
        if (attrs := dict(field.attributes)).get("type") == "hidden"
    }


def observed(response, signer, case):
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert response.wsgi_request.sensitive_post_parameters == "__ALL__"
    assert AccessRecord.objects.filter(
        request_ref=response["X-Request-ID"],
        account=signer,
        object_type="cases.case",
        object_id=str(case.pk),
        patient_at_read_id=case.patient_id,
    ).exists()


def shows_call(response, call, place, text):
    html = response.content.decode()
    assert html.count('id="report-call-log-heading"') == 1
    assert f"<strong>{place}</strong>" in html and WARNING in html
    assert call.recipient_name in html and text in html
    assert reverse("reports:call_log", args=[call.case_id]) in html
    assert IDENTIFIER_VALUE not in html
    for private in (call.contact.email, call.reason, call.recorded_by.email):
        if private:
            assert private not in html
    assert all(text not in value for value in hidden(response).values())
    assert "data-vr-forget-content" in html and "data-vr-kept" not in html


@pytest.mark.parametrize("change", ["conversation", "placement", "placement-undo"])
def test_original_reviews_current_print_information_and_never_issues_a_stale_preview(
    client, drafted, signer, call, placement, change
):
    client.force_login(signer)
    url = reverse("reports:sign", args=[drafted.pk])
    first = client.get(url)
    observed(first, signer, drafted)
    shows_call(first, call, AFTER.label, WORDING)
    assert first.content.index(b'id="report-diagnosis-heading"') < first.content.index(
        b'id="report-call-log-heading"'
    )
    old = hidden(first)
    assert set(old) == {"csrfmiddlewaretoken", "seen"}
    if change == "conversation":
        calls.record_call(**recording(signer, drafted, call.contact, prior=call, message=UPDATED))
    else:
        placement(BEFORE)
        if change == "placement-undo":
            placement(AFTER)

    refusal = client.post(url, {"seen": old["seen"], "confirm_password": PASSWORD})
    observed(refusal, signer, drafted)
    assert not ReportVersion.objects.exists()
    assert b"Not signed" in refusal.content and b"and call log" in refusal.content
    assert PASSWORD.encode() not in refusal.content
    text = UPDATED if change == "conversation" else WORDING
    place = BEFORE if change == "placement" else AFTER
    shows_call(refusal, call, place.label, text)

    current = hidden(refusal)["seen"]
    assert current != old["seen"]
    signed = client.post(url, {"seen": current, "confirm_password": PASSWORD})
    issued = ReportVersion.objects.get()
    assert signed.url == address(issued, "version")
    assert json.loads(issued.content)["call_log"]["placement"] == place.value
    assert json.loads(issued.content)["call_log"]["entries"][0]["message"] == text
    protected = client.get(address(issued, "version"))
    assert text.encode() not in protected.content
    assert client.get(address(issued, "download")).status_code == 403


def test_staff_draft_reader_does_not_gain_call_access(client, drafted, call, make_user):
    url = reverse("reports:sign", args=[drafted.pk])
    call_url = reverse("reports:call_log", args=[drafted.pk])
    reader = make_user("example-draft-reader", "pathologists_assistant")
    client.force_login(reader)
    page = client.get(url)
    observed(page, reader, drafted)
    assert WORDING.encode() not in page.content and call_url.encode() not in page.content
    assert client.get(call_url).status_code == 403


def test_draft_findings_preview_points_to_sign_out_without_displaying_calls(
    client, drafted, signer, call, make_user
):
    url = reverse("signout:preview", args=[drafted.pk])
    assistant = make_user("example-draft-assistant", "pathologists_assistant")
    for user in (signer, assistant):
        client.force_login(user)
        draft = client.get(url)
        assert draft.status_code == 200
        assert b"The pathologist reviews the report and any printed call log at sign-out." in (
            draft.content
        )
        assert WORDING.encode() not in draft.content
        assert call.recipient_name.encode() not in draft.content
        assert b'id="report-call-log-heading"' not in draft.content


def test_addendum_refuses_stale_calls_and_requires_a_fresh_review(
    client, drafted, signer, call, placement
):
    original = sign(signer, drafted)
    client.force_login(signer)
    placement(BEFORE)
    preview = review_addendum(client, original.number)
    observed(preview, signer, drafted)
    shows_call(preview, call, BEFORE.label, WORDING)
    assert set(hidden(preview)) == {"csrfmiddlewaretoken", "step", "seen", "text", "results"}

    calls.record_call(**recording(signer, drafted, call.contact, prior=call, message=UPDATED))
    stale = confirm_addendum(client, original.number, addendum_claim(preview))
    assert stale.status_code == 200 and ReportVersion.objects.count() == 1
    assert b"Review the addendum again" in stale.content
    assert stale.context["preview"] is None and "seen" not in hidden(stale)
    assert UPDATED.encode() not in stale.content

    latest = review_addendum(client, original.number)
    shows_call(latest, call, BEFORE.label, UPDATED)
    signed = confirm_addendum(client, original.number, addendum_claim(latest))
    assert signed.status_code == 302
    added = ReportVersion.objects.get(sequence=2)
    assert json.loads(added.content)["call_log"]["entries"][0]["message"] == UPDATED
    original = ReportVersion.objects.get(pk=original.pk)
    assert json.loads(original.content)["call_log"]["entries"][0]["message"] == WORDING


@pytest.mark.parametrize("change", ["call-only", "mixed", "removed", "removed-with-other-edit"])
def test_saved_amendment_review_checks_changes_and_warns_when_an_earlier_log_disappears(
    client, drafted, signer, call, placement, change
):
    original = sign(signer, drafted)
    client.force_login(signer)
    url = address(original)
    assert client.post(url, opening()).status_code == 302
    amend_entries = {"correct_call_log": "on"}
    if change in {"mixed", "removed-with-other-edit"}:
        amend_entries["site:A"] = SITE
    if change == "removed-with-other-edit":
        amend_entries.pop("correct_call_log")
    unchanged = client.post(url, entries(original, correct_call_log="on"))
    assert b"The printed conversations have not changed" in unchanged.content
    assert AmendmentRevision.objects.count() == 1
    if change.startswith("removed"):
        calls.void_call(**voiding(signer, call))
    else:
        calls.record_call(**recording(signer, drafted, call.contact, prior=call, message=UPDATED))

    assert client.post(url, entries(original, **amend_entries)).status_code == 302
    saved = AmendmentRevision.objects.get(revision=2)
    checked = "correct_call_log" in amend_entries
    assert saved.correct_call_log is checked
    assert client.get(url).context["form"]["correct_call_log"].value() is checked

    pending = amend_entries | {"correct_call_log": "false" if checked else "on"}
    edited = review(client, original, **pending)
    assert b"Save your changes before reviewing" in edited.content and "seen" not in hidden(edited)
    assert AmendmentRevision.objects.count() == 2

    preview = review(client, original, **amend_entries)
    observed(preview, signer, drafted)
    seen = evidence(preview)
    labels = [label for label, _ in preview.context["changes"]]
    assert (PRINTED_CALL_LOG in labels) is checked
    if change.startswith("removed"):
        assert b"Call log removed" in preview.content
        assert b"Authorized recipients of" in preview.content
        assert b'id="report-call-log-heading"' not in preview.content
        assert WORDING.encode() not in preview.content
    else:
        shows_call(preview, call, AFTER.label, UPDATED)
    assert (SITE.encode() in preview.content) == ("site:A" in amend_entries)

    forged = confirm(client, original, seen, correct_call_log="on")
    assert forged.status_code == 200 and ReportVersion.objects.count() == 1
    assert amendments.CHANGED.encode() in forged.content and "seen" not in hidden(forged)
    placement(BEFORE)
    stale = confirm(client, original, seen)
    assert stale.status_code == 200 and ReportVersion.objects.count() == 1
    assert amendments.CHANGED.encode() in stale.content and "seen" not in hidden(stale)
    latest = review(client, original, **amend_entries)
    signed = confirm(client, original, evidence(latest))
    assert signed.status_code == 302
    amended = ReportVersion.objects.get(sequence=2)
    assert ("call_log" in json.loads(amended.content)) != change.startswith("removed")
    assert amended.amendment_revision_id == saved.pk
    original = ReportVersion.objects.get(pk=original.pk)
    assert json.loads(original.content)["call_log"]["entries"][0]["message"] == WORDING

    signer.user_permissions.remove(signer.user_permissions.get(codename=SIGN_OUT_CAPABILITY))
    assert client.get(url).status_code == 403


def test_original_retains_clock_and_print_refusals_without_echoing_confirmation(
    client, drafted, signer, call, monkeypatch
):
    client.force_login(signer)
    url = reverse("reports:sign", args=[drafted.pk])
    seen = hidden(client.get(url))["seen"]
    post = {"seen": seen, "confirm_password": PASSWORD}
    with monkeypatch.context() as patch:
        patch.setattr(services, "_database_clock", lambda: call.recorded_at - timedelta(seconds=1))
        refused = client.post(url, post)
    assert b"The clock precedes the latest call log entry" in refused.content
    assert not ReportVersion.objects.exists()

    def cannot_print(_document):
        raise UnprintableText(["what was communicated in the call log"])

    monkeypatch.setattr(services, "render_pdf", cannot_print)
    refused = client.post(url, post)
    assert b"The report&#x27;s PDF cannot print a character" in refused.content
    assert b"what was communicated in the call log" in refused.content
    assert PASSWORD.encode() not in refused.content
    assert not ReportVersion.objects.exists()
