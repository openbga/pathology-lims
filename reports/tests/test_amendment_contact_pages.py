"""Private reads and actual human contact on a particular signed amendment."""

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from cases.tests.issued import correct_case
from cases.tests.test_corrections import details_of
from clients.models import ClientSite
from clients.services import update_contact
from reports import contacts
from reports.contact_forms import ContactForm
from reports.models import AmendmentContact
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import sign
from reports.tests.test_amendment_contacts import REASON, person, recording
from reports.tests.test_amendment_contacts import issued as issued
from reports.tests.test_amendment_contacts import recipient as recipient
from reports.tests.test_delivery_pages import assert_private, html, noted, seen, url

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]


def checked(response, case, version):
    assert_private(response)
    assert set(noted(response).values_list("object_type", "object_id", "patient_at_read_id")) == {
        ("cases.case", str(case.pk), case.patient_id),
        ("reports.reportversion", str(version.pk), case.patient_id),
    }
    assert noted(response).count() == 2
    assert response.wsgi_request.sensitive_post_parameters == "__ALL__"
    return html(response)


def test_private_history_is_only_for_accessioning_staff_and_only_amendments(
    client, accessioner, supervisor, signer, billing, make_user, clinic, drafted, issued, recipient
):
    original, version = issued
    extra = addendum(signer, drafted, version)
    detail = url("amendment_contacts", version.number)
    entry = contacts.record_contact(**recording(accessioner, version, recipient))
    actions = [
        url("contact_record", version.number),
        url("contact_correct", version.number, entry.pk),
        url("contact_void", version.number, entry.pk),
    ]
    assert client.get(detail).status_code == 302
    for user in (billing, signer, make_user("portal", "supervisor", client=clinic)):
        client.force_login(user)
        for path in [detail, *actions]:
            for request in (client.get, client.post):
                response = request(path)
                assert response.status_code in (403, 405)
                assert recipient.name not in html(response)
                assert not noted(response).exists()
    for user in (accessioner, supervisor, make_user("admin", "admin")):
        client.force_login(user)
        with CaptureQueriesContext(connection) as queries:
            history = checked(client.get(detail), drafted, version)
        assert recipient.name in history
        assert (
            f'aria-label="Correct client contact {recipient.name} (record {recipient.pk})"'
            in history
        )
        for path in actions:
            assert path in history
            checked(client.get(path), drafted, version)
        for query in queries:
            assert not any(
                name in query["sql"]
                for name in ('"content"', '"pdf"', '"amendment_values"', '"patients_patient"')
            )
    assert client.post(detail).status_code == 405
    for issue in (original, extra):
        for action in ("amendment_contacts", "contact_record"):
            response = client.get(url(action, issue.number))
            assert response.status_code == 404 and not noted(response).exists()
    for invalid in (entry.pk + 100, 2**64):
        response = client.get(url("contact_correct", version.number, invalid))
        assert response.status_code == 404 and not noted(response).exists()
    assert AmendmentContact.objects.count() == 1


def test_only_authorized_staff_follow_a_version_to_its_own_contacts_even_after_replacement(
    client, accessioner, signer, billing, drafted, issued
):
    original, version = issued
    extra = addendum(signer, drafted, version)
    replacement = amendment(signer, drafted, version, values=(("site:A", "Another site"),))
    for user in (accessioner, signer, billing):
        client.force_login(user)
        for issue in (original, extra, version, replacement):
            page = client.get(url("version", issue.number))
            assert page.status_code == 200
            permitted = user == accessioner and issue in (version, replacement)
            assert (">Amendment contacts</a>" in html(page)) == permitted
            assert (url("amendment_contacts", issue.number) in html(page)) == permitted


def test_no_contact_or_a_wrong_site_and_copy_recipient_never_substitute_for_the_client(
    client, accessioner, supervisor, issued, drafted, clinic, other_clinic, clinic_site
):
    _, version = issued
    elsewhere = person(other_clinic, "Elsewhere Desk")
    wrong = person(clinic, "Wrong Site", site=clinic_site)
    retired = person(clinic, "Former Contact", active=False)
    client.force_login(accessioner)
    detail = url("amendment_contacts", version.number)
    record = url("contact_record", version.number)
    empty = checked(client.get(detail), drafted, version)
    assert "No active contacts for this order" in empty and record not in empty
    assert "No active contacts for this order" in checked(client.get(record), drafted, version)
    first = person(clinic)
    second = person(clinic)
    choice = client.get(record)
    body = checked(choice, drafted, version)
    for invalid in (elsewhere, wrong, retired):
        assert invalid.name not in body
    for active in (first, second):
        assert f"{active.name} (record {active.pk})" in body
    entry = contacts.record_contact(**recording(accessioner, version, first))
    for row in (first, second):
        update_contact(
            actor=supervisor,
            contact_id=row.pk,
            expected_revision=1,
            reason=REASON,
            name="Former employee",
            is_active=False,
        )
    after = checked(client.get(detail), drafted, version)
    assert first.name in after and "Former employee" not in after
    assert url("contact_correct", version.number, entry.pk) not in after
    void = url("contact_void", version.number, entry.pk)
    assert void in after
    response = client.post(void, {"reason": REASON, "seen": seen(client.get(void))})
    assert response.status_code == 302 and response.url == detail
    assert AmendmentContact.objects.get(supersedes=entry).voided


def test_invalid_actions_retain_authorized_values_and_errors_without_writing_or_leaking(
    client, accessioner, signer, make_user, clinic, issued, drafted, recipient, other_clinic, caplog
):
    _, version = issued
    client.force_login(accessioner)
    record = url("contact_record", version.number)
    data = {
        "seen": seen(client.get(record)),
        "recipient_id": recipient.pk,
        "sender_id": signer.pk,
        "method": "phone",
        "occurred_at": "2000-01-01T00:00",
    }
    portal = make_user("client", client=clinic)
    inactive = make_user("retired", "client_services", is_active=False)
    other = person(other_clinic, "Wrong Clinic")
    for field, bad in (
        ("sender_id", ""),
        ("sender_id", portal.pk),
        ("sender_id", inactive.pk),
        ("recipient_id", other.pk),
        ("recipient_id", 2**64),
        ("method", "Private invented method"),
        ("occurred_at", "2099-01-01T00:00"),
        ("occurred_at", "2000-01-01T00:00"),
    ):
        page = client.post(record, data | {field: bad}, HTTP_X_VR_FORM="1")
        body = checked(page, drafted, version)
        assert page.context["form"].has_error(field)
        assert "Private invented method" not in body and other.name not in body
        if field != "sender_id":
            assert page.context["form"]["sender_id"].value() == str(signer.pk)
        assert seen(page) == data["seen"]
    for field in ("recipient_id", "method"):
        page = client.post(record, data | {field: [data[field], data[field]]})
        assert "Give one answer" in checked(page, drafted, version)
    for token in ("", "bad", [data["seen"], data["seen"]]):
        page = client.post(record, data | {"seen": token})
        body = checked(page, drafted, version)
        assert "out of date" in body and 'name="seen"' not in body
    assert recipient.name not in caplog.text and "Private invented method" not in caplog.text
    assert not AmendmentContact.objects.exists()


def first_second(original):
    # The widget shows seconds. Wait only if the original signature is in this very second.
    instant = original.signed_at.replace(microsecond=0) + timedelta(seconds=1)
    time.sleep(max(0, (instant - timezone.now()).total_seconds()))
    return timezone.localtime(instant).strftime("%Y-%m-%dT%H:%M:%S")


def test_only_whole_organization_and_exact_site_contacts_are_offered_and_rechecked(
    client, accessioner, supervisor, drafted, signer, clinic, clinic_site, recipient
):
    correct_case(
        actor=accessioner,
        case_id=drafted.pk,
        reason=REASON,
        **details_of(drafted, site=clinic_site.pk),
    )
    original = sign(signer, drafted)
    version = amendment(signer, drafted, original)
    another = ClientSite.objects.create(client=clinic, name="Another synthetic site")
    local = person(clinic, "Local contact", site=clinic_site)
    moved = person(clinic, "Changing contact", site=clinic_site)
    elsewhere = person(clinic, "Elsewhere contact", site=another)
    client.force_login(accessioner)
    record = url("contact_record", version.number)
    form = client.get(record)
    body = checked(form, drafted, version)
    assert all(row.name in body for row in (local, moved, recipient))
    assert elsewhere.name not in body
    data = {
        "seen": seen(form),
        "sender_id": signer.pk,
        "recipient_id": moved.pk,
        "method": "in_person",
        "occurred_at": first_second(original),
    }
    update_contact(
        actor=supervisor,
        contact_id=moved.pk,
        expected_revision=1,
        reason=REASON,
        sites=[another],
    )
    stale = checked(client.post(record, data), drafted, version)
    assert "out of date" in stale and moved.name not in stale and 'name="seen"' not in stale
    assert not AmendmentContact.objects.exists()
    data.update(seen=seen(client.get(record)), recipient_id=local.pk)
    assert client.post(record, data).status_code == 302
    assert AmendmentContact.objects.get().recipient == local


def test_record_correct_void_and_stale_do_not_change_other_amendments(
    client, accessioner, signer, issued, drafted, recipient, caplog
):
    original, version = issued
    replacement = amendment(signer, drafted, version, values=(("site:A", "Further site change"),))
    client.force_login(accessioner)
    detail = url("amendment_contacts", version.number)
    record = url("contact_record", version.number)
    form = client.get(record)
    assert "Replaced version" in checked(form, drafted, version)
    data = {
        "seen": seen(form),
        "sender_id": signer.pk,
        "recipient_id": recipient.pk,
        "method": "phone",
        "occurred_at": first_second(original),
    }
    response = client.post(record, data)
    assert response.status_code == 302 and response.url == detail
    prior = AmendmentContact.objects.get()
    assert prior.version_id == version.pk and prior.sender == signer
    assert prior.recorded_by == accessioner and prior.recipient == recipient
    body = checked(client.get(detail), drafted, version)
    assert recipient.name in body and "Phone" in body and "Client told" in body
    assert url("amendment_contacts", replacement.number) in body
    other = client.get(url("amendment_contacts", replacement.number))
    assert recipient.name not in checked(other, drafted, replacement)
    assert client.get(url("contact_void", replacement.number, prior.pk)).status_code == 404
    assert "out of date" in checked(client.post(record, data), drafted, version)
    correct = url("contact_correct", version.number, prior.pk)
    editing = client.get(correct)
    assert editing.context["form"].initial["recipient_id"] == recipient.pk
    correction = data | {"seen": seen(editing), "reason": REASON}
    assert "Change a contact detail" in checked(client.post(correct, correction), drafted, version)
    correction["method"] = "in_person"
    invalid = client.post(correct, correction | {"reason": " "})
    assert invalid.context["form"].has_error("reason")
    assert client.post(correct, correction).url == detail
    current = AmendmentContact.objects.get(supersedes=prior)
    assert current.occurred_at == prior.occurred_at
    assert client.post(correct, correction).url == detail
    assert client.get(correct).status_code == 404
    void = url("contact_void", version.number, current.pk)
    token = seen(client.get(void))
    assert client.post(void, {"seen": token}).context["form"].has_error("reason")
    assert client.post(void, {"seen": token, "reason": REASON}).url == detail
    final = checked(client.get(detail), drafted, version)
    assert "No current contacts recorded" in final and "Client not told" in final
    assert all(value in final for value in ("Phone", "In person", REASON, "voids entry 2"))
    assert REASON not in caplog.text and recipient.name not in caplog.text
    assert AmendmentContact.objects.count() == 3


def test_write_refusal_rechecks_the_reader_before_redisplaying(
    client, accessioner, issued, recipient, monkeypatch
):
    original, version = issued
    client.force_login(accessioner)
    record = url("contact_record", version.number)
    values = {
        "seen": seen(client.get(record)),
        "sender_id": accessioner.pk,
        "recipient_id": recipient.pk,
        "method": "phone",
        "occurred_at": first_second(original),
    }

    def refuse(**kwargs):
        accessioner.groups.clear()
        raise ValidationError("Changed meanwhile.")

    monkeypatch.setattr(contacts, "record_contact", refuse)
    response = client.post(record, values)
    assert response.status_code == 403 and recipient.name not in html(response)
    assert not noted(response).exists() and not AmendmentContact.objects.exists()


@override_settings(TIME_ZONE="America/New_York")
def test_skipped_hour_repeated_hour_and_preserving_the_original_instant(
    accessioner, recipient, drafted
):
    review = SimpleNamespace(version={"case_id": drafted.pk}, prior=None)
    data = {
        "seen": "a" * 64,
        "sender_id": accessioner.pk,
        "recipient_id": recipient.pk,
        "method": "phone",
    }

    def bound(value, **extra):
        return ContactForm(
            data | {"occurred_at": value, **extra}, reader=accessioner, review=review
        )

    with timezone.override("Pacific/Auckland"):
        assert bound("2025-03-09T02:30").has_error("occurred_at")
        ambiguous = "2025-11-02T01:16:25"
        assert bound(ambiguous).has_error("occurrence")
        assert bound(ambiguous, occurrence="invalid").has_error("occurrence")
        for hour, occurrence in ((5, "first"), (6, "second")):
            form = bound(ambiguous, occurrence=occurrence)
            assert form.is_valid(), form.errors
            assert form.cleaned_data["occurred_at"].astimezone(UTC) == datetime(
                2025, 11, 2, hour, 16, 25, tzinfo=UTC
            )
        original = datetime(2025, 11, 2, 6, 16, 25, 541002, tzinfo=UTC)
        review.prior = data | {"occurred_at": original}
        edit = ContactForm(reader=accessioner, review=review)
        assert edit.initial["occurrence"] == "second"
        changed = bound(ambiguous, occurrence="second", method="in_person", reason=REASON)
        assert changed.is_valid(), changed.errors
        assert changed.cleaned_data["occurred_at"] == original
