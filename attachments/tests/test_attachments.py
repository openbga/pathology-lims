"""Attachments on records: added with the change to their record, read only by those who may read
the record, served safely, never changed, withdrawn by a supervisor, and never loaded by list
queries. The records are client organizations and sites (see conftest.py)."""

import json
import logging

import pytest
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.template import Context, Template
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from attachments import owners
from attachments.models import Attachment, AttachmentBlob
from attachments.selectors import files_of
from attachments.services import attach, readable_attachment, withdraw_attachment
from core.models import AccessRecord, AuditEvent

from .conftest import SAMPLES, png_file

SECRET_NAME = "Jane-Synthetic-Doe-requisition.png"


def add_files(owner, actor, files):
    """What a change to the record does: store the files in its transaction."""
    with transaction.atomic():
        return attach(actor=actor, owner=owner, files=files)


def one_file(owner, actor, name="photo.png"):
    return add_files(owner, actor, [png_file(name)])[0]


def get(client, user, attachment):
    client.force_login(user)
    return client.get(reverse("attachments:download", args=[attachment.pk]))


# Adding ------------------------------------------------------------------------------------


def test_the_change_and_its_files_commit_together(agent, clinic):
    with transaction.atomic():
        clinic.notes = "Changed with its files."
        clinic.save()
        stored = attach(actor=agent, owner=clinic, files=[png_file(SECRET_NAME), png_file("b.png")])
    assert [f.original_name for f in stored] == [SECRET_NAME, "b.png"]
    assert all(f.owner_type == "clients.client" and f.owner_id == str(clinic.pk) for f in stored)
    assert all(f.uploaded_by == agent and f.scan_status == "not_scanned" for f in stored)
    assert AttachmentBlob.objects.filter(attachment__in=stored).count() == 2
    assert [f.pk for f in files_of(clinic)] == [f.pk for f in stored]


def test_too_many_files_store_nothing_and_the_change_rolls_back(agent, clinic, settings):
    settings.ATTACHMENT_MAX_FILES = 1
    with pytest.raises(ValidationError, match="at most 1"), transaction.atomic():
        clinic.notes = "Never saved."
        clinic.save()
        attach(actor=agent, owner=clinic, files=[png_file(), png_file()])
    clinic.refresh_from_db()
    assert clinic.notes != "Never saved." and not Attachment.objects.exists()


def test_a_failure_after_the_record_is_saved_rolls_the_change_back(agent, clinic, monkeypatch):
    def broken(**kwargs):
        raise DatabaseError("disk full")

    monkeypatch.setattr(AttachmentBlob.objects, "create", broken)
    with pytest.raises(DatabaseError), transaction.atomic():
        clinic.notes = "Never saved."
        clinic.save()
        attach(actor=agent, owner=clinic, files=[png_file()])
    clinic.refresh_from_db()
    assert clinic.notes != "Never saved." and not Attachment.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_files_are_attached_only_in_the_transaction_of_their_change(agent, clinic):
    assert not connection.in_atomic_block
    with pytest.raises(RuntimeError, match="transaction"):
        attach(actor=agent, owner=clinic, files=[png_file()])
    assert not Attachment.objects.exists()


def test_no_files_store_nothing(agent, clinic):
    assert add_files(clinic, agent, []) == []
    assert add_files(clinic, agent, None) == []
    assert not Attachment.objects.exists()


def test_a_kind_that_is_not_registered_is_refused(agent, clinic):
    owners.unregister("clients.client")
    with pytest.raises(LookupError, match="clients.client"), transaction.atomic():
        attach(actor=agent, owner=clinic, files=[png_file()])
    assert not Attachment.objects.exists()


def test_the_kind_decides_who_may_attach(agent, clinic, hospital, clinic_portal, make_user):
    # A portal account adds files to its own organization, not to another one.
    own = add_files(clinic, clinic_portal, [png_file("more.png")])
    assert own[0].uploaded_by == clinic_portal
    with pytest.raises(PermissionDenied), transaction.atomic():
        attach(actor=clinic_portal, owner=hospital, files=[png_file()])
    # An account with no role may not add files at all.
    with pytest.raises(PermissionDenied), transaction.atomic():
        attach(actor=make_user("roleless"), owner=clinic, files=[png_file()])
    assert Attachment.objects.count() == 1


def test_audit_holds_no_name_or_content(agent, clinic):
    attachment = one_file(clinic, agent, SECRET_NAME)
    event = AuditEvent.objects.get(action="attachment.added")
    payload = json.dumps([event.before, event.after, event.reason])
    assert "Jane" not in payload and "requisition" not in payload
    assert event.after == {
        "owner_type": "clients.client",
        "owner_id": str(clinic.pk),
        "size": attachment.size,
        "content_type": "image/png",
        "sha256": attachment.sha256,
    }
    assert event.actor == agent and event.object_id == str(attachment.pk)
    assert str(attachment) == f"Attachment {attachment.pk}"


# Reading -----------------------------------------------------------------------------------


def test_download_headers(client, agent, clinic):
    attachment = one_file(clinic, agent, SECRET_NAME)
    response = get(client, agent, attachment)
    assert response.status_code == 200
    assert response.content == SAMPLES["photo.png"]
    assert response["Content-Type"] == "image/png"
    disposition = response["Content-Disposition"]
    assert disposition == f'attachment; filename="attachment-{attachment.pk}.png"'
    assert "Jane" not in disposition
    assert response["Content-Length"] == str(attachment.size)
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in response["Content-Security-Policy"]
    assert "no-store" in response["Cache-Control"]
    assert response["Cross-Origin-Resource-Policy"] == "same-origin"


def test_download_is_get_only_and_needs_sign_in(client, agent, clinic):
    attachment = one_file(clinic, agent)
    response = client.get(reverse("attachments:download", args=[attachment.pk]))
    assert response.status_code == 302 and "/accounts/login/" in response["Location"]
    client.force_login(agent)
    assert client.post(reverse("attachments:download", args=[attachment.pk])).status_code == 405
    assert client.get(reverse("attachments:download", args=[999999])).status_code == 404


def test_every_staff_role_reads_and_an_account_without_a_role_does_not(
    client, make_user, agent, clinic
):
    attachment = one_file(clinic, agent)
    for role in (
        "admin",
        "supervisor",
        "histotechnologist",
        "pathologist",
        "client_services",
        "billing",
    ):
        assert get(client, make_user(f"reader_{role}", role), attachment).status_code == 200, role
    assert get(client, make_user("without_a_role"), attachment).status_code == 403


def test_a_download_is_recorded_without_the_name(client, agent, clinic, caplog):
    attachment = one_file(clinic, agent, SECRET_NAME)
    caplog.set_level(logging.DEBUG)
    assert get(client, agent, attachment).status_code == 200
    record = AccessRecord.objects.get()
    assert (record.kind, record.object_type, record.object_id) == (
        "file",
        "attachments.attachment",
        str(attachment.pk),
    )
    assert record.account_id == agent.pk
    assert "Jane" not in caplog.text and "requisition" not in caplog.text
    # A download that is not found leaves no record.
    assert client.get(reverse("attachments:download", args=[999999])).status_code == 404
    assert AccessRecord.objects.count() == 1


def test_a_portal_account_reaches_only_the_files_of_its_own_organization(
    client, agent, clinic, hospital, clinic_portal, make_user
):
    own = one_file(clinic, agent)
    other = one_file(hospital, agent)
    assert get(client, clinic_portal, own).status_code == 200
    assert get(client, clinic_portal, other).status_code == 404  # a guessed id of another's file
    other_portal = make_user("hospital_portal", client=hospital)
    assert get(client, other_portal, own).status_code == 404


def test_a_site_scoped_portal_account_reaches_only_its_sites_files(
    client, agent, north_portal, north, south
):
    on_north = one_file(north, agent)
    on_south = one_file(south, agent)
    assert get(client, north_portal, on_north).status_code == 200
    assert get(client, north_portal, on_south).status_code == 404


def test_readable_attachment_answers_by_the_kinds_selector(agent, clinic, clinic_portal, hospital):
    attachment = one_file(clinic, agent)
    assert readable_attachment(agent, attachment.pk) == attachment
    assert readable_attachment(clinic_portal, attachment.pk) == attachment
    other = one_file(hospital, agent)
    with pytest.raises(ObjectDoesNotExist):
        readable_attachment(clinic_portal, other.pk)
    with pytest.raises(ObjectDoesNotExist):
        readable_attachment(agent, 999999)


def test_a_file_whose_kind_is_no_longer_registered_is_not_found(client, agent, clinic):
    attachment = one_file(clinic, agent)
    owners.unregister("clients.client")
    with pytest.raises(ObjectDoesNotExist):
        readable_attachment(agent, attachment.pk)
    assert get(client, agent, attachment).status_code == 404


def test_the_registry_names_its_kinds():
    assert owners.kind_of("clients.client").label == "clients.client"
    with pytest.raises(LookupError):
        owners.kind_of("nothing.registered")


# Withdrawing -------------------------------------------------------------------------------


def test_portal_never_reaches_a_withdrawn_file(client, agent, supervisor, clinic, clinic_portal):
    first = one_file(clinic, agent)
    second = one_file(clinic, agent, "two.png")
    withdraw_attachment(actor=supervisor, attachment_id=first.pk, reason="Wrong record")
    assert get(client, clinic_portal, first).status_code == 404
    assert get(client, clinic_portal, second).status_code == 200


def test_withdrawal_is_supervisor_only_with_a_reason_and_staff_see_it_labelled(
    client, agent, supervisor, clinic
):
    attachment = one_file(clinic, agent)
    with pytest.raises(PermissionDenied):
        withdraw_attachment(actor=agent, attachment_id=attachment.pk, reason="x")
    with pytest.raises(ValidationError):
        withdraw_attachment(actor=supervisor, attachment_id=attachment.pk, reason=" ")
    withdraw_attachment(actor=supervisor, attachment_id=attachment.pk, reason="Wrong patient label")
    with pytest.raises(ValidationError, match="already withdrawn"):
        withdraw_attachment(actor=supervisor, attachment_id=attachment.pk, reason="Again")
    assert get(client, agent, attachment).status_code == 403
    assert get(client, supervisor, attachment).status_code == 200
    attachment.refresh_from_db()
    assert attachment.is_withdrawn and attachment.withdrawn_by == supervisor
    event = AuditEvent.objects.get(action="attachment.withdrawn")
    assert event.reason == "Wrong patient label" and event.actor == supervisor
    assert event.before == {"withdrawn": False} and event.after["withdrawn"] is True
    assert "name" not in json.dumps(event.after)


def test_a_portal_account_cannot_withdraw(clinic_portal, agent, clinic):
    attachment = one_file(clinic, agent)
    with pytest.raises(PermissionDenied):
        withdraw_attachment(actor=clinic_portal, attachment_id=attachment.pk, reason="x")
    attachment.refresh_from_db()
    assert not attachment.is_withdrawn


def test_a_supervisor_cannot_withdraw_a_file_of_a_record_they_cannot_read(
    agent, supervisor, clinic
):
    attachment = one_file(clinic, agent)
    kind = owners.kind_of("clients.client")
    owners.register(
        "clients.client",
        readable=lambda user: type(clinic).objects.none(),
        attachable=kind.attachable,
        page_url=kind.page_url,
    )
    with pytest.raises(Attachment.DoesNotExist):
        withdraw_attachment(actor=supervisor, attachment_id=attachment.pk, reason="Not mine")


@pytest.mark.urls("attachments.tests.withdraw_urls")
def test_withdraw_page(client, agent, supervisor, clinic, clinic_portal):
    attachment = one_file(clinic, agent)
    url = reverse("file-withdraw", args=[attachment.pk])
    client.force_login(agent)
    assert client.get(url).status_code == 404
    client.force_login(clinic_portal)
    assert client.get(url).status_code == 403
    client.force_login(supervisor)
    page = client.get(url)
    assert page.status_code == 200
    assert "Reason for withdrawal" in page.content.decode()
    empty = client.post(url, {"reason": " "})
    assert empty.status_code == 200 and "required" in empty.content.decode().lower()
    response = client.post(url, {"reason": "Attached to the wrong organization"})
    assert response.status_code == 302
    assert response["Location"] == reverse("clients:client-detail", args=[clinic.pk])
    attachment.refresh_from_db()
    assert attachment.withdrawal_reason == "Attached to the wrong organization"
    # Withdrawn already: a second attempt shows the refusal on the page.
    again = client.post(url, {"reason": "Again"})
    assert again.status_code == 200 and "already withdrawn" in again.content.decode()


# History and storage -----------------------------------------------------------------------


def test_attachments_and_bytes_cannot_be_changed_or_deleted(agent, clinic):
    attachment = one_file(clinic, agent)
    for statement in (
        "UPDATE attachments_attachment SET original_name = 'x' WHERE id = %s",
        "DELETE FROM attachments_attachment WHERE id = %s",
        "UPDATE attachments_attachmentblob SET data = '\\x00' WHERE attachment_id = %s",
        "DELETE FROM attachments_attachmentblob WHERE attachment_id = %s",
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statement, [attachment.pk])


# The files of a record on its page ---------------------------------------------------------

FILES = '{% include "attachments/_files.html" %}'


def render(owner, audience, user, **extra):
    return Template(FILES).render(
        Context({"owner": owner, "audience": audience, "user": user, **extra})
    )


def test_list_queries_never_load_bytes(agent, supervisor, clinic, clinic_portal):
    for _ in range(3):
        add_files(clinic, agent, [png_file(), png_file("b.png")])
    for user, audience in ((supervisor, "staff"), (clinic_portal, "portal")):
        with CaptureQueriesContext(connection) as queries:
            html = render(clinic, audience, user)
        sql = " ".join(q["sql"] for q in queries.captured_queries).lower()
        assert "attachmentblob" not in sql and '"data"' not in sql
        assert len(queries.captured_queries) <= 3  # the files, and the supervisor check
        assert html.count("/attachments/") >= 6
        assert "Not scanned" in html


@pytest.mark.urls("attachments.tests.withdraw_urls")
def test_the_files_of_a_record_for_each_audience(agent, supervisor, clinic, clinic_portal):
    add_files(clinic, agent, [png_file("kept.png"), png_file("gone.png")])
    gone = Attachment.objects.get(original_name="gone.png")
    withdraw_attachment(actor=supervisor, attachment_id=gone.pk, reason="Wrong file")
    portal = render(clinic, "portal", clinic_portal, withdraw_route="file-withdraw")
    assert "kept.png" in portal and "gone.png" not in portal and "Withdraw" not in portal
    staff = render(clinic, "staff", agent, withdraw_route="file-withdraw")
    assert "gone.png" in staff and "Withdrawn" in staff and "Withdraw file" not in staff
    assert f"/attachments/{gone.pk}/" not in staff  # only supervisors download a withdrawn file
    boss = render(clinic, "staff", supervisor, withdraw_route="file-withdraw")
    assert f"/attachments/{gone.pk}/" in boss
    kept = Attachment.objects.get(original_name="kept.png")
    assert reverse("file-withdraw", args=[kept.pk]) in boss
    assert reverse("file-withdraw", args=[gone.pk]) not in boss  # a withdrawn file stays so
    # Without the host's route there is no button to offer.
    assert "Withdraw file" not in render(clinic, "staff", supervisor)


def test_a_record_without_files_shows_nothing(clinic, agent):
    assert render(clinic, "staff", agent).strip() == ""
