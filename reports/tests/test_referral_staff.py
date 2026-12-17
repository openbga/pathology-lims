"""Staff navigation, refusals and signing for an exact local send-out summary."""

from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from django.conf import settings
from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import PATIENT_CAPABILITY
from attachments.models import Attachment
from cases.models import MAX_PARTS, designator_for
from core.models import AccessKind, AccessRecord
from referrals import dispatch, sources
from referrals.tests.test_dispatch import correction
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_sources import NAME, NUMBER, SECOND, action, intake
from reports import addendum_views, amendment_fields
from reports.amendment_forms import AmendmentForm
from reports.models import ADDENDUM_TEXT_MAX, AmendmentRevision, ReportVersion
from reports.services import ADDENDUM_CHANGED
from reports.tests import test_amendment_staff as amend_page
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import IDENTIFIER_VALUE, PASSWORD
from reports.tests.test_addendum_staff import claim, report, start
from reports.tests.test_marker_amendment_size import submitted
from reports.tests.test_marker_issuance import VALUES
from reports.tests.test_referral_release import LABEL, REVISED, SUMMARY, issue, place
from reports.tests.test_referral_release import linked as linked
from reports.tests.test_referral_release import sent as sent

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]
PRIVATE_REASON = "Private synthetic receipt note."
WITHDRAWAL = "The outside report was withdrawn from use."


def history(sent):
    return reverse("referrals:source-history", args=[sent.case_id, sent.pk])


def entry(target, source):
    return reverse("reports:add_addendum", args=[target.number], query={"referral": source.pk})


def add_post(client, url, source, step="preview", **changes):
    return client.post(
        url, {"step": step, "referral_source": str(source.pk), "text": SUMMARY, **changes}
    )


def signature(client, url, source, shown, **changes):
    return add_post(
        client,
        url,
        source,
        "confirm",
        **({"seen": claim(shown), "confirm_password": PASSWORD} | changes),
    )


def assert_private(response, forbidden=()):
    assert "no-store" in response["Cache-Control"]
    assert response.wsgi_request.sensitive_post_parameters == "__ALL__"
    for word in (
        NUMBER.strip(),
        NAME,
        IDENTIFIER_VALUE,
        PASSWORD,
        'data-vr-keep="',
        "data-vr-kept",
        *Attachment.objects.values_list("sha256", flat=True),
        *forbidden,
    ):
        assert word not in response.content.decode()


def assert_history_read(response, actor, case):
    records = AccessRecord.objects.filter(
        request_ref=response["X-Request-ID"],
        account=actor,
        kind=AccessKind.HISTORY,
        object_type="cases.case",
        object_id=str(case.pk),
        capacity="laboratory",
        patient_at_read_id=case.patient_id,
        emergency_use_id=None,
    )
    assert records.count() == 1


def test_addendum_preserves_the_exact_summary_through_edit_and_password_retry(
    client, linked, sent, viewer_signer, supervisor, outside
):
    case, target, _ = linked
    annex = place(supervisor)
    source = sources.upload(
        **intake(
            supervisor,
            sent,
            SECOND,
            reason=PRIVATE_REASON,
            laboratory_revision_ids=[annex.pk, outside.pk],
        )
    )
    client.force_login(viewer_signer)
    url = entry(target, source)
    listing = client.get(history(sent))
    assert url.encode() in listing.content
    assert_history_read(listing, viewer_signer, case)
    page = client.get(url)
    assert page.context["form"]["text"].label == LABEL
    assert page.context["form"].fields["text"].max_length == ADDENDUM_TEXT_MAX
    assert "results" not in page.context["form"].fields
    assert f"{history(sent)}#original-{source.pk}".encode() in page.content
    original_attachment = Attachment.objects.get(owner_id=str(source.pk))
    original_download = reverse("attachments:download", args=[original_attachment.pk])
    assert original_download.encode() in page.content
    downloaded = client.get(original_download, HTTP_REFERER=url)
    assert downloaded.status_code == 200 and downloaded.content == SECOND
    assert "no-store" in downloaded["Cache-Control"]
    assert (
        AccessRecord.objects.filter(
            request_ref=downloaded["X-Request-ID"],
            account=viewer_signer,
            kind=AccessKind.FILE,
            object_type="attachments.attachment",
            object_id=str(original_attachment.pk),
            patient_at_read_id=source.patient_id,
            emergency_use_id=None,
        ).count()
        == 1
    )
    for bad in (" ", "x" * (ADDENDUM_TEXT_MAX + 1)):
        refused = add_post(client, url, source, text=bad)
        assert refused.context["form"].has_error("text")
        assert refused.context["preview"] is None
    reviewed = add_post(client, url, source)
    assert reviewed.context["preview"].referral.pk == source.pk
    text = reviewed.content.decode()
    assert text.index(annex.name) < text.index(outside.name)
    assert all(address in text for address in [annex.address, outside.address])
    edited = signature(client, url, source, reviewed, edit="1")
    assert edited.context["form"]["text"].value() == SUMMARY
    assert edited.context["form"]["referral_source"].value() == str(source.pk)
    assert edited.context["preview"] is None
    wrong = signature(client, url, source, reviewed, confirm_password="Wrong example password")
    assert wrong.context["form"].has_error("confirm_password")
    assert claim(wrong) == claim(reviewed)
    assert wrong.context["form"]["confirm_password"].value() is None
    for response in (page, reviewed, edited, wrong):
        assert_private(response, (PRIVATE_REASON, "Wrong example password"))
        assert_history_read(response, viewer_signer, case)
    issued = signature(client, url, source, wrong)
    version = ReportVersion.objects.get(referral_source_id=source.pk)
    assert issued.status_code == 302 and issued.url == report(version.number)
    assert version.supplements_id == target.pk
    assert_history_read(issued, viewer_signer, case)
    assert b"Original unavailable for this addendum" in client.get(url).content


def test_addendum_refuses_dropped_ambiguous_wrong_target_and_stale_source(
    client, linked, sent, viewer_signer, supervisor, signer
):
    case, target, source = linked
    client.force_login(viewer_signer)
    url = entry(target, source)
    shown = add_post(client, url, source)
    unrelated = addendum(signer, case, target)
    for wrong in (
        f"{url}&completion=1",
        f"{url}&referral={source.pk}",
        start(target.number) + "?referral=9999999999999",
        start(target.number) + "?referral=9223372036854775808",
        entry(unrelated, source),
    ):
        assert client.get(wrong).status_code == 404
    assert add_post(client, start(target.number), source).status_code == 404
    assert add_post(client, url, source, referral_source="").status_code == 404
    assert add_post(client, url, source, referral_source=[source.pk, source.pk]).status_code == 404
    for data in (
        {"text": [SUMMARY, SUMMARY]},
        {"step": ["confirm", "preview"]},
        {"results": "Forged separate result"},
    ):
        body = {"step": "preview", "referral_source": source.pk, "text": SUMMARY} | data
        refused = client.post(url, body)
        assert refused.context["preview"] is None
        assert ADDENDUM_CHANGED.encode() in refused.content
    new = sources.upload(**intake(supervisor, sent, SECOND))
    rejected = signature(client, url, source, shown, confirm_password="Wrong example password")
    assert b"Original unavailable for this addendum" in rejected.content
    assert b'name="confirm_password"' not in rejected.content
    assert entry(unrelated, new).encode() in client.get(history(sent)).content
    moved = signature(client, entry(unrelated, new), new, shown)
    assert moved.context["preview"] is None and ADDENDUM_CHANGED.encode() in moved.content
    assert set(
        ReportVersion.objects.filter(report__case=case).values_list("referral_source_id", flat=True)
    ) == {None}


def test_addendum_redraws_when_the_same_originals_review_changes_during_preview(
    client, linked, sent, supervisor, viewer_signer, monkeypatch
):
    _, target, source = linked
    client.force_login(viewer_signer)
    url = entry(target, source)
    preview = addendum_views._preview
    updated = "Corrected synthetic test."

    def changing(*args):
        dispatch.correct(**correction(supervisor, sent, test=updated))
        return preview(*args)

    with monkeypatch.context() as patch:
        patch.setattr(addendum_views, "_preview", changing)
        refused = add_post(client, url, source)
    assert refused.context["preview"] is None
    assert refused.context["form"]["text"].value() == SUMMARY
    assert ADDENDUM_CHANGED.encode() in refused.content
    assert updated.encode() in refused.content
    assert b'name="seen"' not in refused.content
    fresh = add_post(client, url, source)
    assert fresh.context["preview"].referral.pk == source.pk
    assert fresh.context["preview"].referral.test == updated


def test_amendment_keeps_current_selection_on_errors_and_requires_fresh_successor_approval(
    client, linked, sent, viewer_signer, supervisor
):
    case, target, source = linked
    added = issue(viewer_signer, case, target, source)
    successor = sources.upload(**intake(supervisor, sent, SECOND, reason=PRIVATE_REASON))
    client.force_login(viewer_signer)
    url = amend_page.address(added)
    assert client.post(url, amend_page.opening()).url == url
    form = client.get(url).context["form"]
    token = form.editor.referral.token
    options = {"referral_token": token, "referral_summary": REVISED, "site:A": "Replacement site"}
    assert not form["referral_token"].value()
    missing = client.post(url, submitted(form, referral_summary=REVISED))
    assert missing.context["form"].has_error("referral_token")
    invalid = client.post(url, submitted(form, **(options | {"reason": ""})))
    assert "checked" in str(invalid.context["form"]["referral_token"])
    assert invalid.context["form"]["referral_summary"].value() == REVISED
    duplicate = submitted(form, **options) | {"referral_token": [token, token]}
    assert b"Amendment stopped" in client.post(url, duplicate).content
    assert client.post(url, submitted(form, **options)).url == url
    saved = client.get(url).context["form"]
    assert saved.editor.referral_selected and saved.editor.referral.pk == successor.pk
    preview = client.post(url, submitted(saved, "preview"))
    assert preview.context["preview"].values["site:A"] == "Replacement site"
    assert preview.context["preview"].referral.pk == successor.pk
    seen = amend_page.evidence(preview)

    third = sources.upload(**intake(supervisor, sent, SECOND, report_number="Another example"))
    refused = amend_page.confirm(client, added, seen, confirm_password="Wrong example password")
    assert b"Send-out review required" in refused.content
    assert b'name="confirm_password"' not in refused.content
    stale = client.post(url, submitted(saved))
    current = stale.context["form"]
    assert current.has_error("referral_token")
    assert current.editor.referral_changed and current.editor.referral.pk == third.pk
    rendered = str(current["referral_token"])
    assert token not in rendered and current.editor.referral.token in rendered
    assert "checked" not in rendered
    assert current["referral_summary"].value() == REVISED
    assert current["site:A"].value() == "Replacement site"
    assert AmendmentRevision.objects.count() == 2

    confirmed = submitted(current, **{"referral_token": current.editor.referral.token})
    assert client.post(url, confirmed).url == url
    next_form = client.get(url).context["form"]
    checked = client.post(url, submitted(next_form, "preview"))
    assert checked.context["preview"].referral.pk == third.pk
    wrong = amend_page.confirm(
        client,
        added,
        amend_page.evidence(checked),
        revision=3,
        confirm_password="Wrong example password",
    )
    assert amend_page.evidence(wrong) == amend_page.evidence(checked)
    assert wrong.context["form"]["confirm_password"].value() is None
    for response in (invalid, preview, refused, stale, checked, wrong):
        assert_private(response, (PRIVATE_REASON, "Wrong example password"))
        assert_history_read(response, viewer_signer, case)
    result = amend_page.confirm(client, added, amend_page.evidence(wrong), revision=3)
    corrected = ReportVersion.objects.get(replaces_id=added.pk)
    assert result.status_code == 302 and result.url == report(corrected.number)
    assert corrected.amendment_revision.referral_source_id == third.pk


def test_withdrawal_and_later_replacement_keep_exact_staff_links_and_attribution(
    client, linked, sent, viewer_signer, supervisor, signer, billing
):
    case, target, original = linked
    added = issue(viewer_signer, case, target, original)
    sources.withdraw(**(action(supervisor, sent) | {"reason": PRIVATE_REASON}))
    client.force_login(viewer_signer)
    h = client.get(history(sent))
    assert (
        amend_page.address(added).encode() in h.content
        and entry(target, original).encode() not in h.content
    )
    url = amend_page.address(added)
    assert client.post(url, amend_page.opening()).url == url
    editor = client.get(url)
    form = editor.context["form"]
    assert form.editor.referral.withdrawn and b"Original withdrawn" in editor.content
    assert b">Download original PDF" not in editor.content
    assert (
        client.post(
            url,
            submitted(form, referral_token=form.editor.referral.token, referral_summary=WITHDRAWAL),
        ).url
        == url
    )
    checked = client.post(url, submitted(client.get(url).context["form"], "preview"))
    assert WITHDRAWAL.encode() in checked.content
    assert_private(checked, (PRIVATE_REASON,))
    assert amend_page.confirm(client, added, amend_page.evidence(checked)).status_code == 302
    correction = ReportVersion.objects.get(replaces_id=added.pk)
    later = amendment(signer, case, correction, values=[("site:A", "New ordinary change")])
    latest_shared = amendment(signer, case, target, values=[("site:A", "Other shared change")])

    client.force_login(billing)
    historic = str(amend_page.main(client.get(report(added.number))))
    assert f"{history(sent)}#original-{original.pk}" in historic
    assert "Send-out review required" not in historic
    assert correction.number in historic
    newest = client.get(report(later.number))
    body = str(amend_page.main(newest))
    assert "Withdrawal explanation" in body and "The original summary is historical." in body
    assert f'href="{report(correction.number)}"' in body
    assert correction.signoff.signer_name in body
    assert latest_shared.number in body and "Earlier shared findings" in body
    assert f"From addendum {added.number}" not in body
    assert f"The added findings from {added.number} remain current" not in body
    assert_private(newest, (SUMMARY, WITHDRAWAL, PRIVATE_REASON))
    assert f"{history(sent)}#original-{original.pk}" in body
    assert_history_read(newest, billing, case)
    history_page = client.get(history(sent)).content.decode()
    assert f'href="{report(added.number)}"' in history_page
    assert f'href="{report(later.number)}"' in history_page
    assert amend_page.address(later) not in history_page


@pytest.mark.parametrize("correction", [False, True])
def test_expired_grant_cannot_retry_a_review(client, linked, sent, viewer_signer, correction):
    case, target, source = linked
    client.force_login(viewer_signer)
    if correction:
        target = issue(viewer_signer, case, target, source)
        url = amend_page.address(target)
        client.post(url, amend_page.opening())
        editor = client.get(url).context["form"]
        client.post(
            url,
            submitted(
                editor, referral_summary=REVISED, referral_token=editor.editor.referral.token
            ),
        )
        reviewed = client.post(url, submitted(client.get(url).context["form"], "preview"))
    else:
        url = entry(target, source)
        reviewed = add_post(client, url, source)

    permission = viewer_signer.user_permissions.get(codename=PATIENT_CAPABILITY)
    CapabilityEnd.objects.create(
        user=viewer_signer, permission=permission, ends_at=timezone.now() - timedelta(days=1)
    )
    response = (
        amend_page.confirm(client, target, amend_page.evidence(reviewed))
        if correction
        else signature(client, url, source, reviewed)
    )
    assert response.status_code == 403
    assert SUMMARY.encode() not in response.content and REVISED.encode() not in response.content
    assert ReportVersion.objects.filter(report__case=case).count() == (2 if correction else 1)
    assert url.encode() not in client.get(history(sent)).content


def test_submit_of_review_with_duplicate_factors_cannot_issue(client, linked, viewer_signer):
    _, target, source = linked
    url = entry(target, source)
    client.force_login(viewer_signer)
    shown = add_post(client, url, source)
    body = urlencode(
        [
            ("step", "confirm"),
            ("referral_source", source.pk),
            ("text", SUMMARY),
            ("seen", claim(shown)),
            ("confirm_password", "Wrong example password"),
            ("confirm_password", PASSWORD),
        ]
    )
    response = client.post(url, body, content_type="application/x-www-form-urlencoded")
    assert response.context["preview"] is None
    assert ADDENDUM_CHANGED.encode() in response.content
    assert ReportVersion.objects.count() == 1


def test_referral_selection_and_wording_survive_switching_amendment_output_groups():
    designators = [designator_for(index) for index in range(1, MAX_PARTS + 1)]
    outputs = [f"S26-000001-A1-{index}" for index in range(1, 1168)]
    source = {
        "case": {},
        "patient": {"identifier": None},
        "parts": [{"designator": designator} for designator in designators],
        "diagnoses": [{"parts": [designator]} for designator in designators],
        "markers": [{"output": output, "choice": None, **VALUES} for output in outputs],
    }
    distant_field = f"marker:{outputs[-1]}:proportion"
    proposals = {distant_field: "+0.0100"}
    token = "a" * 64
    editor = SimpleNamespace(
        fields=amendment_fields.fields(source, identity=True, saved=proposals, referral=True),
        draft_id=1,
        revision=2,
        source_id=1,
        source_changed=False,
        category_changed=False,
        category_id=1,
        category_revision=1,
        reason="Correct example wording.",
        correct_call_log=False,
        values=proposals,
        referral=SimpleNamespace(token=token),
        referral_required=True,
        referral_selected=False,
        referral_changed=False,
    )
    categories = [("1:1", "Example")]
    options = {"categories": categories, "editor": editor}
    initial = AmendmentForm(**options)
    assert len(initial.fields) + 3 < settings.DATA_UPLOAD_MAX_NUMBER_FIELDS
    last_group = list(initial.fields["output_group"].choices)[-1][0]
    body = submitted(
        initial, "outputs", output_group=last_group, referral_token=token, referral_summary=REVISED
    )
    switching = AmendmentForm(QueryDict(urlencode(body)), group="1", **options)
    assert switching.is_valid(), switching.errors
    switched = switching.switch_outputs(categories)
    assert switched[distant_field].value() == proposals[distant_field]
    assert switched["referral_summary"].value() == REVISED
    assert switched["referral_token"].value() == token
    assert "checked" in str(switched["referral_token"])
