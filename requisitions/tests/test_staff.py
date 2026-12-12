"""Staff request tests for requisition follow-up. Every record is synthetic."""

from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from cases.models import Case
from cases.services import accession_case
from cases.tests.issued import cancel_case
from cases.tests.test_pages import data  # noqa: F401 - complete, synthetic accession POST
from catalog.services import update_reason
from clients.models import Client, ClientContact, ClientSite
from clients.services import update_contact
from core.models import AccessKind, AccessRecord, AuditEvent
from reports.tests.conftest import sign
from requisitions.models import Contact, Decision, Deficiency, OralRequest

from .helpers import contact, gross, oral, raised

pytestmark = pytest.mark.django_db


def action(name, case, target=None, file=None):
    args = [case.pk]
    if target is not None:
        args.append(target.pk)
    if file is not None:
        args.append(file.pk)
    return reverse(f"requisitions:{name}", args=args)


def shown(client, url):
    page = client.get(url)
    assert page.status_code == 200
    return page.context["form"]["shown"].value()


def test_accession_keeps_optional_inputs_and_refuses_a_stale_reason(
    client,
    accessioner,
    supervisor,
    clinic,
    reason,
    data,  # noqa: F811
):
    client.force_login(accessioner)
    url = reverse("cases:new", query={"client": clinic.pk})
    at = timezone.localtime().replace(microsecond=0) - timedelta(days=1)
    intake_data = {
        **data,
        "deficiency_reason": f"{reason.pk}:{reason.revision}",
        "deficiency_part": "1",
        "deficiency_kind": "failure",
        "deficiency_note": "Fictional container issue.",
        "oral_requested_at": at.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    add = client.post(url, {**intake_data, "add_part": "1"})
    assert add.context["form"]["deficiency_part"].value() == "1"
    lookup = client.post(url, {**intake_data, "find_patient": "1"})
    assert lookup.context["form"]["oral_requested_at"].value() == intake_data["oral_requested_at"]
    assert b"Fictional container issue." in lookup.content
    update_reason(
        actor=supervisor,
        reason_id=reason.pk,
        expected_revision=reason.revision,
        name="Container leaked",
        reason="Revised wording",
    )
    stale = client.post(url, intake_data)
    assert stale.context["form"].errors["deficiency_reason"]
    assert b"Fictional container issue." in stale.content
    assert not Case.objects.exists()
    intake_data["deficiency_reason"] = f"{reason.pk}:{reason.revision + 1}"
    save = client.post(url, intake_data)
    assert save.status_code == 302
    issue = Deficiency.objects.get()
    assert issue.holding and issue.specimen_failure and issue.part.designator == "A"
    assert issue.reason_name == "Container leaked"
    assert OralRequest.objects.get().requested_at == at
    assert client.post(url, intake_data).status_code == 302
    assert Deficiency.objects.count() == OralRequest.objects.count() == 1


def test_staff_actions_scope_roles_targets_and_contact_choices(
    client, case, another_case, reason, accessioner, billing, clinic, participant, make_user
):
    issue = raised(accessioner, another_case, reason)
    request = oral(accessioner, case)
    case_url = reverse("cases:detail", args=[another_case.pk])
    other = Client.objects.create(name="Synthetic External Office")
    outsider = ClientContact.objects.create(
        name="Unscoped participant", client=other, phone="+000 555 0102"
    )
    for account in (billing, make_user("portal-intake", client=clinic)):
        client.force_login(account)
        for url in (
            action("raise", case),
            action("contact", another_case, issue),
            action("decide", another_case, issue),
            action("oral", case),
            action("solicit", case, request),
            action("authorize", case, request),
        ):
            assert client.get(url).status_code == 403
            assert client.post(url, {}).status_code in (403, 405)
    client.force_login(billing)
    page = client.get(case_url)
    assert b"On requisition hold" in page.content
    assert b'id="requisition-deficiencies"' in page.content
    assert issue.note.encode() not in page.content
    assert action("raise", another_case).encode() not in page.content
    client.force_login(accessioner)
    assert client.get(action("contact", case, issue)).status_code == 404
    assert client.post(action("decide", case, issue), {}).status_code == 404
    assert client.get(action("authorize", another_case, request)).status_code == 404
    url = action("contact", another_case, issue)
    page = client.get(url)
    assert participant.name.encode() in page.content
    assert outsider.name.encode() not in page.content
    refused = client.post(
        url,
        {
            "shown": page.context["form"]["shown"].value(),
            "staff_id": accessioner.pk,
            "result": "reached",
            "method": "phone",
            "when": "now",
            "client_contact_id": outsider.pk,
        },
    )
    assert refused.context["form"].errors["client_contact_id"]
    assert not Contact.objects.exists()


def test_record_contact_keeps_earlier_time_and_relabels_with_same_issue_confirmation(
    client, case, accessioner, reason, participant
):
    issue = raised(accessioner, case, reason)
    url = action("contact", case, issue)
    client.force_login(accessioner)
    post = {
        "shown": shown(client, url),
        "staff_id": accessioner.pk,
        "result": "confirmed",
        "method": "phone",
        "when": "earlier",
        "client_contact_id": participant.pk,
        "occurred_at": timezone.localtime(issue.raised_at - timedelta(seconds=1)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        ),
    }
    invalid = client.post(url, post)
    assert b"The contact predates the issue or request." in invalid.content
    assert not Contact.objects.exists()
    post.update(when="now", occurred_at="")
    assert client.post(url, post).status_code == 302
    recorded = Contact.objects.get()
    assert recorded.occurred_at >= issue.raised_at
    decide = action("decide", case, issue)
    decision_post = {
        "shown": shown(client, decide),
        "outcome": "relabel",
        "note": "Relabelling confirmed by the submitting office.",
    }
    assert client.post(decide, decision_post).context["form"].errors["confirmation_id"]
    response = client.post(decide, {**decision_post, "confirmation_id": recorded.pk}, follow=True)
    assert b"Relabelled" in response.content and participant.name.encode() in response.content
    assert not response.context["requisition_held"]
    assert Decision.objects.get().confirmation == recorded
    assert participant.name not in str(list(AuditEvent.objects.values("before", "after")))


def test_rejection_requires_current_material_review_and_explicit_cancellation(
    client, case, accessioner, supervisor, reason
):
    gross(supervisor, case.parts.get(designator="A"))
    issue = raised(accessioner, case, reason)
    client.force_login(accessioner)
    url = action("decide", case, issue)
    screen = client.get(url)
    for label in (
        b"Affected parts",
        b"Material to review before rejection",
        b"Rejection will cancel",
    ):
        assert label in screen.content
    post = {
        "shown": screen.context["form"]["shown"].value(),
        "outcome": "reject",
        "note": "Fictional material could not be accepted.",
        "condition": "Container leaked.",
        "disposition": "Part rejected.",
    }
    missing_review = client.post(url, post)
    assert missing_review.context["form"].errors["reviewed_material"]
    missing_cancel = client.post(url, {**post, "reviewed_material": "on"})
    assert missing_cancel.context["form"].errors["cancel"]
    contact(supervisor, issue)
    stale = client.post(url, {**post, "reviewed_material": "on", "cancel": "on"})
    assert b"This page is out of date" in stale.content
    assert post["note"].encode() in stale.content
    form = stale.context["form"]
    assert form["shown"].value() != post["shown"]
    assert not form["reviewed_material"].value() and not form["cancel"].value()
    assert not Decision.objects.exists()
    post.update(shown=form["shown"].value(), reviewed_material="on", cancel="on")
    result = client.post(url, post, follow=True)
    assert b"Decision recorded." in result.content
    case.refresh_from_db()
    assert case.cancelled_at and Decision.objects.get().reviewed_material
    assert action("raise", case).encode() not in result.content
    assert AccessRecord.objects.filter(kind=AccessKind.RECORD, object_id=str(case.pk)).exists()


def test_authorization_attachment_names_never_echo_and_last_withdrawal_reopens_pending(
    client, case, another_case, accessioner, supervisor, viewer_accessioner
):
    request = oral(accessioner, case)
    other = oral(accessioner, another_case)
    authorize = action("authorize", case, request)
    client.force_login(accessioner)
    token = shown(client, authorize)
    invalid = client.post(
        authorize,
        {"shown": token, "files": SimpleUploadedFile("Synthetic Patient.bad", b"bad")},
    )
    assert b"Synthetic Patient" not in invalid.content
    assert invalid.context["form"].errors["files"]
    accepted = client.post(
        authorize,
        {
            "shown": token,
            "files": SimpleUploadedFile("Synthetic Patient.txt", b"Synthetic authorization"),
        },
        follow=True,
    )
    assert b"Written authorization attached." in accepted.content
    assert b"Synthetic Patient" not in accepted.content
    file = request_files().get()
    assert reverse("attachments:download", args=[file.pk]).encode() not in accepted.content
    withdraw = action("authorization-withdraw", case, request, file)
    download = reverse("attachments:download", args=[file.pk])
    assert client.get(download).status_code == 404
    assert client.post(withdraw, {"reason": "Wrong authorization"}).status_code == 404
    client.force_login(viewer_accessioner)
    assert client.get(download).content == b"Synthetic authorization"
    assert client.get(withdraw).status_code == 404
    client.force_login(supervisor)
    assert (
        client.get(action("authorization-withdraw", another_case, other, file)).status_code == 404
    )
    assert client.get(withdraw).status_code == 200
    refusal = client.post(withdraw, {})
    assert refusal.context["form"].errors["reason"]
    accepted = client.post(
        withdraw,
        {"shown": shown(client, withdraw), "reason": "Wrong authorization", "confirmed": "on"},
        follow=True,
    )
    assert b"Authorization withdrawn." in accepted.content and b"Pending" in accepted.content
    assert b"Synthetic Patient" not in accepted.content
    assert client.post(withdraw, {"reason": "Repeated"}).status_code == 200
    file.refresh_from_db()
    assert file.withdrawal_reason == "Wrong authorization"
    assert AccessRecord.objects.filter(kind=AccessKind.FILE, object_id=str(file.pk)).exists()


def request_files():
    from attachments.models import Attachment
    from requisitions.selectors import AUTHORIZATIONS

    return Attachment.objects.filter(owner_type=AUTHORIZATIONS)


def test_cancelled_follow_up_is_readable_but_posts_are_refused(client, case, accessioner, reason):
    issue = raised(accessioner, case, reason)
    request = oral(accessioner, case)
    client.force_login(accessioner)
    url = action("solicit", case, request)
    old = shown(client, url)
    cancel_case(actor=accessioner, case_id=case.pk, reason="Synthetic case cancellation.")
    refused = client.post(
        url,
        {
            "shown": old,
            "staff_id": accessioner.pk,
            "result": "attempted",
            "method": "phone",
            "when": "now",
        },
    )
    assert b"This case was cancelled." in refused.content
    assert not Contact.objects.exists()
    detail = client.get(reverse("cases:detail", args=[case.pk]))
    assert issue.note.encode() in detail.content
    assert b"Open when cancelled" in detail.content
    assert url.encode() not in detail.content


def test_contact_stops_showing_a_participant_who_no_longer_serves_the_case_site(
    client, accessioner, supervisor, clinic, clinic_site, accession_args, reason, participant
):
    case = accession_case(actor=accessioner, **accession_args(site=clinic_site))
    other_site = ClientSite.objects.create(client=clinic, code="SOUTH", name="South office")
    issue = raised(accessioner, case, reason)
    client.force_login(accessioner)
    url = action("contact", case, issue)
    page = client.get(url)
    assert participant.name.encode() in page.content
    assert b"data-vr-kept-fields=" not in page.content
    assert "no-store" in page["Cache-Control"]
    post = {
        "shown": page.context["form"]["shown"].value(),
        "staff_id": accessioner.pk,
        "result": "reached",
        "method": "phone",
        "when": "now",
        "client_contact_id": participant.pk,
    }
    update_contact(
        actor=supervisor,
        contact_id=participant.pk,
        expected_revision=participant.revision,
        reason="The contact changed offices.",
        sites=[other_site],
    )
    refused = client.post(url, post)
    assert refused.context["form"].errors["client_contact_id"]
    assert participant.name.encode() not in refused.content
    assert refused.context["form"]["method"].value() == "phone"
    assert not Contact.objects.exists()
    post.update(shown=shown(client, url), result="attempted", client_contact_id="")
    saved = client.post(url, post)
    assert saved.status_code == 302
    assert Contact.objects.get().client_name == ""


def test_signed_case_allows_only_existing_administrative_and_oral_follow_up(
    client, drafted, accessioner, reason, signer, renderer
):
    issue = raised(accessioner, drafted, reason, holding=False)
    oral_request = oral(accessioner, drafted)
    sign(signer, drafted)
    client.force_login(accessioner)
    page = client.get(reverse("cases:detail", args=[drafted.pk]))
    raise_url = action("raise", drafted)
    decide = action("decide", drafted, issue)
    authorize = action("authorize", drafted, oral_request)
    assert raise_url.encode() not in page.content
    assert decide.encode() in page.content and authorize.encode() in page.content
    assert b"This case is closed." in client.post(raise_url, {}).content
    form = client.get(decide).context["form"]
    assert [value for value, _ in form.fields["outcome"].choices] == ["", "accept"]
    accepted = client.post(
        decide,
        {"shown": form["shown"].value(), "outcome": "accept", "note": "Directory details checked."},
    )
    assert accepted.status_code == 302
    assert (
        client.post(
            authorize,
            {
                "shown": shown(client, authorize),
                "files": SimpleUploadedFile("Authorization.txt", b"Synthetic authorization"),
            },
        ).status_code
        == 302
    )
    assert request_files().count() == 1
