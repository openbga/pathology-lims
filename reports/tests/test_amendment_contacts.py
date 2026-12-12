"""Human notice is a private, independently correctable history on one signed amendment."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone

from access_review.tests.conftest import reader as reader
from access_review.tests.conftest import review_grant as review_grant
from access_review.tests.test_merges import entries, event_key
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from clients.models import ClientContact
from clients.services import update_contact
from core.models import AuditEvent
from jobs.models import Notice
from reports import contacts, delivery
from reports.contact_selectors import amended_versions, contact_history, contact_review
from reports.models import AmendmentContact, AmendmentRevision, ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import sign
from reports.tests.test_database import guard, run
from reports.tests.test_review_round1_storage import (
    applied,
    archive,
    historical_archive,
    migrate,
    restore_release,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

REASON = "Correct the synthetic call log."
MIGRATION = "0011_amendment_contacts"


def person(clinic, name="Example Clerk", *, site=None, active=True):
    row = ClientContact.objects.create(
        client=clinic, name=name, email="synthetic@example.invalid", is_active=active
    )
    if site:
        row.sites.add(site)
    return row


@pytest.fixture
def recipient(clinic):
    return person(clinic)


@pytest.fixture
def issued(drafted, signer):
    first = sign(signer, drafted)
    return first, amendment(signer, drafted, first)


def recording(actor, version, recipient, *, prior=None, **changes):
    return {
        "actor": actor,
        "number": version.number,
        "sender_id": actor.pk,
        "recipient_id": recipient.pk,
        "method": "phone",
        "occurred_at": version.signed_at,
        "supersedes_id": prior.pk if prior else None,
        "reason": REASON if prior else "",
        "seen": contact_review(actor, version.number, prior.pk if prior else None).seen,
    } | changes


def voiding(actor, version, prior):
    return {
        "actor": actor,
        "number": version.number,
        "supersedes_id": prior.pk,
        "reason": REASON,
        "seen": contact_review(actor, version.number, prior.pk, void=True).seen,
    }


def events():
    return AuditEvent.objects.filter(action__startswith="report.amendment_contact_")


def test_actual_contact_can_precede_the_correction_and_preserves_only_private_names(
    issued, recipient, accessioner, signer, supervisor, patient, duplicate, reader, mailoutbox
):
    original, version = issued
    prior_notices = list(Notice.objects.values())
    before = archive(ReportVersion, ReportFile, AmendmentRevision)
    instant = original.signed_at
    assert instant < version.signed_at
    first = contacts.record_contact(
        **recording(accessioner, version, recipient, sender_id=signer.pk, occurred_at=instant)
    )
    assert first.occurred_at == instant < version.signed_at <= first.recorded_at
    assert first.recorded_by == accessioner and first.sender == signer
    assert first.recipient == recipient and first.recipient_revision == recipient.revision
    assert first.sender_name == signer.username and first.recorded_by_name == accessioner.username
    assert first.recipient_name == recipient.name and first.method == "phone"
    assert first.sequence == 1 and not first.reason
    change = events().get()
    assert (change.object_type, change.object_id, change.actor, change.action) == (
        "reports.reportversion",
        str(version.pk),
        accessioner,
        contacts.RECORDED,
    )
    assert change.after == {"entry": first.pk, "supersedes": None}
    assert not change.before and not change.reason
    assert archive(*before) == before
    assert not mailoutbox and list(Notice.objects.values()) == prior_notices
    merge(supervisor, duplicate, patient)
    key = event_key(contacts.RECORDED, ReportVersion(pk=version.pk))
    assert key in entries(reader, patient=patient.pk)
    assert key not in entries(reader, patient=duplicate.pk)
    shown, history = contact_history(supervisor, version.number)
    assert shown["patient_id"] == patient.pk and shown["client_told"]
    assert history[0]["recipient_name"] == recipient.name


def test_independent_histories_freeze_names_and_allow_void_after_retirement(
    issued, clinic, recipient, accessioner, supervisor, signer
):
    _, version = issued
    first = contacts.record_contact(**recording(accessioner, version, recipient))
    second = contacts.record_contact(
        **recording(supervisor, version, person(clinic, "Example Two"))
    )
    corrected = contacts.record_contact(
        **recording(supervisor, version, recipient, prior=first, sender_id=signer.pk)
    )
    assert corrected.sender == signer and corrected.supersedes == first
    assert corrected.recorded_by == supervisor and corrected.reason == REASON
    assert events().get(action=contacts.CORRECTED).reason == ""
    update_contact(
        actor=supervisor,
        contact_id=recipient.pk,
        expected_revision=1,
        reason=REASON,
        name="Changed name",
        is_active=False,
    )
    signer.is_active = False
    signer.save(update_fields=["is_active"])
    current = amended_versions(accessioner)
    assert current.get().client_told
    end = contacts.void_contact(**voiding(accessioner, version, corrected))
    assert current.get().client_told
    assert end.voided and end.reason == REASON and end.supersedes == corrected
    assert not end.sender_id and not end.recipient_id and not end.occurred_at
    contacts.void_contact(**voiding(accessioner, version, second))
    assert not current.get().client_told
    assert events().filter(action=contacts.VOIDED, reason="").count() == 2
    _, history = contact_history(accessioner, version.number)
    assert [row["sequence"] for row in history] == [1, 2, 3, 4, 5]
    assert [row["prior_sequence"] for row in history] == [None, None, 1, 3, 2]
    assert [row["replaced_by"] for row in history] == [3, 5, 4, None, None]
    assert history[0]["recipient_name"] == history[2]["recipient_name"] == recipient.name
    assert history[2]["sender_name"] == signer.username
    for entry in (first, end):
        with pytest.raises(AmendmentContact.DoesNotExist):
            contact_review(accessioner, version.number, entry.pk)


def test_only_the_exact_issued_amendment_accepts_a_contact_even_after_further_issues(
    issued, drafted, signer, accessioner, recipient
):
    original, version = issued
    before = recording(accessioner, version, recipient)
    added = addendum(signer, drafted, version)
    for wrong in (original.number, added.number, "S26-999999-R3", 3):
        with pytest.raises(ReportVersion.DoesNotExist):
            contact_history(accessioner, wrong)
        with pytest.raises(ValidationError):
            contacts.record_contact(**(before | {"number": wrong}))
    with pytest.raises(ValidationError, match="out of date"):
        contacts.record_contact(**before)
    before = recording(accessioner, version, recipient)
    newer = amendment(signer, drafted, version, values=[("site:B", "Second example")])
    for change in ({}, {"number": newer.number}):
        with pytest.raises(ValidationError, match="out of date"):
            contacts.record_contact(**(before | change))
    entry = contacts.record_contact(**recording(accessioner, version, recipient))
    assert entry.version_id == version.pk
    assert contact_history(accessioner, version.number)[0]["replacement_number"] == newer.number
    assert amended_versions(accessioner).get(client_told=False).pk == newer.pk
    with pytest.raises(AmendmentContact.DoesNotExist):
        contact_review(accessioner, newer.number, entry.pk)
    with pytest.raises(ValidationError):
        contacts.void_contact(**(voiding(accessioner, version, entry) | {"number": newer.number}))


def test_staff_and_recipient_must_be_eligible_when_the_record_is_made(
    issued,
    recipient,
    clinic,
    clinic_site,
    other_clinic,
    accessioner,
    billing,
    make_user,
    supervisor,
):
    _, version = issued
    caller = make_user("example-caller", "pathologist")
    portal = make_user("example-portal", client=clinic)
    other = person(other_clinic, "Other clinic")
    not_our_site = person(clinic, "Another site", site=clinic_site)
    retired = person(clinic, "Retired contact", active=False)
    request = recording(accessioner, version, recipient, sender_id=caller.pk)
    for denied in (billing, portal, make_user("no-role", is_staff=True, is_superuser=True)):
        with pytest.raises(PermissionDenied):
            contact_history(denied, version.number)
        with pytest.raises(PermissionDenied):
            contacts.record_contact(**(request | {"actor": denied}))
    for wrong in (other, not_our_site, retired):
        with pytest.raises(ValidationError) as refusal:
            contacts.record_contact(**(request | {"recipient_id": wrong.pk}))
        assert wrong.name not in str(refusal.value)
    with pytest.raises(ValidationError):
        contacts.record_contact(**(request | {"sender_id": portal.pk}))
    caller.groups.clear()
    with pytest.raises(ValidationError):
        contacts.record_contact(**request)
    accessioner.groups.clear()
    with pytest.raises(PermissionDenied):
        contact_review(accessioner, version.number)
    with pytest.raises(PermissionDenied):
        contacts.record_contact(**request)
    assert not events().exists()
    assert contacts.record_contact(**recording(supervisor, version, recipient)).sequence == 1


def test_stale_review_wrong_action_no_op_or_bad_data_add_nothing(
    issued, accessioner, supervisor, recipient
):
    first, version = issued
    before = recording(accessioner, version, recipient)
    update_contact(
        actor=supervisor,
        contact_id=recipient.pk,
        expected_revision=1,
        reason=REASON,
        name="Another example",
    )
    with pytest.raises(ValidationError, match="out of date"):
        contacts.record_contact(**before)
    request = recording(accessioner, version, recipient)
    for wrong in (
        {"actor": supervisor},
        {"sender_id": True},
        {"sender_id": None},
        {"recipient_id": True},
        {"recipient_id": 2**65},
        {"method": "portal"},
        {"method": ""},
        {"method": 1},
        {"reason": REASON},
        {"seen": "x" * 64},
        {"seen": None},
        {"seen": "ç" * 64},
        {"occurred_at": None},
        {"occurred_at": version.signed_at.replace(tzinfo=None)},
        {"occurred_at": first.signed_at - timedelta(microseconds=1)},
        {"occurred_at": timezone.now() + timedelta(hours=1)},
    ):
        with pytest.raises(ValidationError):
            contacts.record_contact(**(request | wrong))
    assert not events().exists()
    row = contacts.record_contact(**request)
    with pytest.raises(ValidationError, match="out of date"):
        contacts.record_contact(**request)
    correct = recording(accessioner, version, recipient, prior=row)
    void = voiding(accessioner, version, row)
    with pytest.raises(ValidationError, match="Change a contact detail"):
        contacts.record_contact(**correct)
    with pytest.raises(ValidationError):
        contacts.void_contact(**(void | {"seen": correct["seen"]}))
    for reason in ("", " ", "x" * 2001, "\x00"):
        with pytest.raises(ValidationError):
            contacts.record_contact(**(correct | {"method": "fax", "reason": reason}))
        with pytest.raises(ValidationError):
            contacts.void_contact(**(void | {"reason": reason}))
    assert AmendmentContact.objects.get() == row and events().count() == 1


def test_clock_regression_tie_and_failed_audit(issued, accessioner, recipient, monkeypatch):
    _, version = issued
    request = recording(accessioner, version, recipient)
    monkeypatch.setattr(delivery, "_now", lambda: version.signed_at - timedelta(seconds=1))
    with pytest.raises(ValidationError, match="clock"):
        contacts.record_contact(**request)
    monkeypatch.setattr(delivery, "_now", lambda: version.signed_at)

    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(contacts, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            contacts.record_contact(**request)
    assert not AmendmentContact.objects.exists() and not events().exists()
    row = contacts.record_contact(**request)
    new = contacts.void_contact(**voiding(accessioner, version, row))
    assert row.recorded_at == new.recorded_at == version.signed_at


def test_database_enforces_order_scope_chronology_and_immutable_history(
    issued, recipient, accessioner, other_clinic
):
    original, version = issued
    row = contacts.record_contact(**recording(accessioner, version, recipient))
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        AmendmentContact.objects.filter(pk=row.pk).update(reason="Changed")
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        run("DELETE FROM reports_amendmentcontact")
    other = person(other_clinic)
    data = AmendmentContact.objects.values().get()
    del data["id"]
    change = data | {"sequence": 2, "supersedes_id": row.pk, "method": "fax", "reason": REASON}
    for wrong in (
        {"sequence": 4},
        {"method": "phone"},
        {"method": "portal"},
        {"reason": ""},
        {"reason": "x" * 2001},
        {"reason": " \t "},
        {"sender_id": None},
        {"recipient_id": None},
        {"recipient_id": other.pk},
        {"recipient_revision": 999},
        {"recipient_name": "Different"},
        {"occurred_at": original.signed_at - timedelta(seconds=1)},
        {"occurred_at": row.recorded_at + timedelta(seconds=1)},
        {"recorded_at": version.signed_at - timedelta(seconds=1)},
        {"recorded_at": timezone.now() + timedelta(days=1)},
        {"voided": True},
        {"version_id": original.pk, "sequence": 1, "supersedes_id": None, "reason": ""},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentContact.objects.create(**(change | wrong))
    end = contacts.void_contact(**voiding(accessioner, version, row))
    with pytest.raises(IntegrityError), transaction.atomic():
        AmendmentContact.objects.create(
            **(change | {"sequence": 3, "recorded_at": end.recorded_at, "supersedes_id": end.pk})
        )
    assert AmendmentContact.objects.count() == 2


@pytest.mark.django_db(transaction=True)
def test_migrate_over_existing_amendment_but_never_drop_a_contact(issued, accessioner, recipient):
    _, version = issued
    latest = applied()
    old = ("reports", "0010_amendment_rules")
    snapshot = archive(ReportVersion, ReportFile, AmendmentRevision, AuditEvent)
    historical = historical_archive(old, *snapshot)
    with restore_release():
        migrate(old)
        assert ("reports", MIGRATION) not in applied()
        assert archive(*historical) == historical
    assert latest == applied() and archive(*snapshot) == snapshot
    row = contacts.record_contact(**recording(accessioner, version, recipient))
    with restore_release():
        with pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0011"):
            migrate(old)
        assert AmendmentContact.objects.get() == row
    assert applied() == latest


def test_reversal_also_guards_audit_history_without_a_row(accessioner):
    AuditEvent.objects.create(
        actor=accessioner,
        action=contacts.RECORDED,
        object_type="reports.reportversion",
        object_id="1",
    )
    with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
        run(guard("reports", MIGRATION))
