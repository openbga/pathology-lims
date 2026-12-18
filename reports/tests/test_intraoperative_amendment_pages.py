"""Review numbered consultation corrections through the ordinary staff amendment flow."""

from datetime import timedelta

import pytest
from django import forms

from accounts.models import KeptDraft
from accounts.roles import SIGN_OUT_CAPABILITY
from core.models import AccessRecord, AuditEvent, SignOff
from intraoperative.models import Kind
from intraoperative.tests.factories import conversation, correlation, receipt, result
from jobs.models import Notice
from reports import amendments, calls, intraoperative_fields
from reports.amendment_fields import BAD_SELECTION
from reports.models import AmendmentDraft, AmendmentRevision, ReportVersion
from reports.selectors import version_content
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import part_ids, sign
from reports.tests.test_amendment_staff import (
    address,
    confirm,
    entries,
    evidence,
    opening,
    reads,
    review,
)
from reports.tests.test_call_history import voiding
from reports.tests.test_intraoperative_release import PRELIMINARY, REASON, void
from reports.tests.test_pages import html
from signout.diagnosis import save_diagnosis

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

WORDING = "intraoperative:1:preliminary"
DEFERRAL = "intraoperative:1:deferred"
CALL = "intraoperative:1:call"
OUTCOME = "intraoperative:1:outcome"
REVISED = "Corrected synthetic wording.\nSecond line."


@pytest.fixture
def issued(signer, drafted):
    correlation(signer, result(signer, receipt(signer, drafted), preliminary=PRELIMINARY))
    return sign(signer, drafted)


def test_grouped_renewal_keeps_number_gaps_repeated_parts_and_exact_review(
    client, signer, viewer_signer, assigned
):
    a, b = part_ids(assigned)
    save_diagnosis(
        actor=signer, case_id=assigned.pk, parts=[a, b], text="Original grouped example."
    )
    correlation(signer, result(signer, receipt(signer, assigned, a), preliminary=PRELIMINARY))
    void(signer, receipt(signer, assigned, a))
    correlation(signer, result(signer, receipt(signer, assigned, a)))
    touch = result(signer, receipt(signer, assigned, b, kind=Kind.TOUCH), deferred=True)
    correlation(signer, touch, outcome="deferred")
    original = sign(signer, assigned)
    earlier = version_content(viewer_signer, original.number)
    client.force_login(signer)
    url = address(original)
    assert client.post(url, opening(reason=REASON)).url == url
    draft = AmendmentDraft.objects.get()
    shown = client.get(url)
    reads(shown, signer, assigned, original, draft=draft)
    form = shown.context["form"]
    assert list(form.consultations) == ["1", "3", "4"]
    assert [field.name for field in form.consultations["1"]] == [WORDING, DEFERRAL, CALL, OUTCOME]
    assert [field.label for field in form.consultations["3"]] == [
        f"{name} (consultation 3, part A)"
        for name in (
            "Preliminary diagnosis",
            "Preliminary deferral",
            "Communication",
            "Correlation",
        )
    ]
    assert "intraoperative:4:deferred" not in form.fields
    assert "clear_" + WORDING not in form.fields
    assert not any(field.value() for group in form.consultations.values() for field in group)
    assert PRELIMINARY.splitlines()[0] not in html(shown)
    assert "Original grouped example." not in html(shown)
    assert "data-vr-kept" not in html(shown)
    assert "data-vr-forget-content" in html(shown)
    assert isinstance(form.fields[WORDING].widget, forms.Textarea)
    assert form.fields[WORDING].max_length == 4000
    assert form.fields[WORDING].widget.attrs["autocomplete"] == "off"
    assert list(form.fields[DEFERRAL].choices) == [
        ("", "Leave unchanged"),
        ("yes", "Yes"),
        ("no", "No"),
    ]
    assert isinstance(form.fields[CALL], forms.ChoiceField)
    assert form.fields[OUTCOME].required is False

    changes = {"comment:A,B": "Corrected grouped example.", WORDING: REVISED, DEFERRAL: "yes"}
    for key, value in (
        (OUTCOME, "agreement"),
        ("intraoperative:3:outcome", "minor"),
        ("intraoperative:4:outcome", "deferred"),
    ):
        refused = client.post(url, entries(original, reason=REASON, **changes))
        reads(refused, signer, assigned, original, draft=draft)
        form = refused.context["form"]
        assert form.errors[key] == [intraoperative_fields.RENEW]
        assert all(form[name].value() == text for name, text in changes.items())
        assert 'name="seen"' not in html(refused)
        changes[key] = value
    assert draft.revisions.count() == 1
    assert ReportVersion.objects.count() == SignOff.objects.count() == 1
    stored = client.post(url, entries(original, reason=REASON, **changes))
    assert stored.url == url and draft.revisions.get(revision=2).amendment_values == changes
    reviewed = review(client, original, reason=REASON, **changes)
    reads(reviewed, signer, assigned, original, draft=draft)
    assert reviewed.context["changes"] == [
        ("Comment (A, B)", changes["comment:A,B"]),
        ("Preliminary diagnosis (consultation 1, part A)", REVISED),
        ("Preliminary deferral (consultation 1, part A)", "Yes"),
        ("Correlation (consultation 1, part A)", "Agreement"),
        ("Correlation (consultation 3, part A)", "Minor discrepancy"),
        ("Correlation (consultation 4, part B)", "Deferred"),
    ]
    released = confirm(client, original, evidence(reviewed))
    corrected = ReportVersion.objects.get(replaces_id=original.pk)
    assert released.url == address(corrected, "version")
    body = version_content(viewer_signer, corrected.number)
    assert body["amendment"]["reason"] == REASON
    assert body["diagnoses"][0]["comment"] == changes["comment:A,B"]
    rows = body["intraoperative"]["entries"]
    assert [row["number"] for row in rows] == [1, 3, 4]
    assert [row["outcome"] for row in rows] == ["agreement", "minor", "deferred"]
    assert {row["corrected_in"] for row in rows} == {corrected.number}
    assert all(
        (new["reviewer"], new["reviewed_at"]) == (old["reviewer"], old["reviewed_at"])
        for new, old in zip(rows, earlier["intraoperative"]["entries"], strict=True)
    )
    assert version_content(viewer_signer, original.number) == earlier
    audit = str(
        (
            list(AuditEvent.objects.filter(action__startswith="report.").values()),
            list(Notice.objects.values()),
        )
    )
    assert REASON not in audit and REVISED.splitlines()[0] not in audit
    assert not KeptDraft.objects.exists()


def test_stale_communication_requires_new_choice_or_explicitly_leaving_it(
    client, issued, signer, viewer_signer, drafted, monkeypatch
):
    client.force_login(viewer_signer)
    url = address(issued)
    assert client.post(url, opening(reason=REASON)).url == url
    editor = client.get(url)
    field = editor.context["form"].fields[CALL]
    assert list(field.choices) == [("", "Leave unchanged")]
    assert "No replacement communications are available" in html(editor)
    assert not field.required
    for key, value in ((CALL, "99999"), ("clear_" + CALL, "on")):
        refused = client.post(url, entries(issued, reason=REASON, **{key: value, WORDING: REVISED}))
        assert refused.context["form"][WORDING].value() == REVISED
        assert (intraoperative_fields.STALE_CALL if key == CALL else BAD_SELECTION) in html(refused)
    assert AmendmentRevision.objects.count() == 1

    call = conversation(
        signer,
        drafted,
        message="Private synthetic communication.",
        occurred_at=drafted.received_at + timedelta(microseconds=82),
    )
    choice = str(call.sequence)
    data = {CALL: choice, WORDING: REVISED, OUTCOME: "major", "reason": REASON}
    available = dict(client.get(url).context["form"].fields[CALL].choices)
    assert available.keys() == {"", choice}
    assert available[choice].startswith(f"Communication {choice} · ")
    assert client.post(url, entries(issued, **data)).url == url
    reviewed = review(client, issued, **data)
    assert reviewed.context["changes"] == [
        ("Preliminary diagnosis (consultation 1, part A)", REVISED),
        ("Communication (consultation 1, part A)", available[choice]),
        ("Correlation (consultation 1, part A)", "Major discrepancy"),
    ]
    assert call.message not in html(reviewed) and call.recipient_name not in html(reviewed)
    seen = evidence(reviewed)
    calls.void_call(**voiding(signer, call))

    def unexpected_sign(**kwargs):
        pytest.fail("A stale consultation reached the signing service.")

    with monkeypatch.context() as patch:
        patch.setattr(amendments, "sign_amendment", unexpected_sign)
        stale = confirm(client, issued, seen)
    form = stale.context["form"]
    assert "Consultation choices changed" in html(stale)
    assert not stale.context["unavailable_findings"]
    assert 'value="confirm"' not in html(stale) and 'name="seen"' not in html(stale)
    assert not stale.context["can_review"]
    assert form[WORDING].value() == REVISED and form[OUTCOME].value() == "major"
    assert form["reason"].value() == REASON
    assert list(form.fields[CALL].choices) == [("", "Choose again"), ("keep", "Leave unchanged")]
    assert available[choice] not in html(stale)
    assert SignOff.objects.count() == ReportVersion.objects.count() == 1
    assert AmendmentRevision.objects.count() == 2

    refused = client.post(url, entries(issued, revision=2, **(data | {CALL: ""})))
    assert refused.context["form"].has_error(CALL, "required")
    assert refused.context["form"][WORDING].value() == REVISED
    assert client.post(url, entries(issued, revision=2, **(data | {CALL: "keep"}))).url == url
    fresh = review(client, issued, revision=3, **(data | {CALL: ""}))
    assert all("Communication" not in label for label, _ in fresh.context["changes"])
    fresh_seen = evidence(fresh)
    assert fresh_seen != seen
    wrong_password = confirm(
        client, issued, fresh_seen, revision=3, confirm_password="Incorrect synthetic password."
    )
    assert wrong_password.context["form"].has_error("confirm_password")
    assert evidence(wrong_password) == fresh_seen
    assert ReportVersion.objects.count() == SignOff.objects.count() == 1
    assert confirm(client, issued, fresh_seen, revision=3).status_code == 302


def test_consultation_amendment_rechecks_sign_out_grant_and_draft_ownership(
    client, issued, signer, viewer_signer
):
    client.force_login(signer)
    url = address(issued)
    assert client.post(url, opening(reason=REASON)).url == url
    data = {WORDING: REVISED, OUTCOME: "minor", "reason": REASON}
    assert client.post(url, entries(issued, **data)).url == url
    seen = evidence(review(client, issued, **data))
    client.force_login(viewer_signer)
    assert REVISED.splitlines()[0] not in html(client.get(url))
    assert confirm(client, issued, seen).status_code == 403
    signer.user_permissions.remove(signer.user_permissions.get(codename=SIGN_OUT_CAPABILITY))
    client.force_login(signer)
    for denied in (client.get(url), confirm(client, issued, seen)):
        assert denied.status_code == 403
        assert REVISED.splitlines()[0] not in html(denied)
        assert not AccessRecord.objects.filter(request_ref=denied["X-Request-ID"]).exists()
    assert ReportVersion.objects.count() == SignOff.objects.count() == 1


def test_ordinary_amendment_does_not_offer_or_accept_consultation_fields(client, signer, drafted):
    first = sign(signer, drafted)
    client.force_login(signer)
    url = address(first)
    assert client.post(url, opening()).url == url
    editor = client.get(url)
    assert not editor.context["form"].consultations
    assert "Intraoperative consultations" not in html(editor)
    refused = client.post(url, entries(first, **{WORDING: REVISED, OUTCOME: "minor"}))
    assert BAD_SELECTION in html(refused)
    ordinary = {"site:A": "Corrected synthetic site."}
    assert client.post(url, entries(first, **ordinary)).url == url
    assert confirm(client, first, evidence(review(client, first, **ordinary))).status_code == 302
