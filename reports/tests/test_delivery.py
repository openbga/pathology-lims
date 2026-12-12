"""Staff selection, release and recording of synthetic copies."""

from datetime import date, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone

from accounts.models import User
from cases.models import Case
from cases.tests import issued
from cases.tests.test_corrections import details_of
from clients.clinicians import update_affiliation, update_clinician
from clients.models import ClientSite, Clinician, ClinicianAffiliation
from clients.services import update_site
from core.models import AuditEvent
from patients.services import create_patient
from reports import copies, delivery, services
from reports import delivery_selectors as read
from reports.models import (
    CopyRecipient,
    CopyWithdrawal,
    DeliveryMethod,
    ManualDelivery,
    ReportDestination,
    ReportFile,
    ReportVersion,
)
from reports.selectors import preview_content, signing_blockers
from reports.tests.conftest import nothing_signed, seen_by, sign

REASON = "Corrected the synthetic instruction."
ENDPOINT = "Synthetic office reception desk"


@pytest.fixture
def link(other_clinic):
    clinician = Clinician.objects.create(
        family_name="Zzrecipient", given_names="Qqcopy", credentials="MD"
    )
    site = ClientSite.objects.create(client=other_clinic, name="Example Annex")
    return ClinicianAffiliation.objects.create(clinician=clinician, client=other_clinic, site=site)


def selection(actor, case, link, method="portal"):
    return {
        "actor": actor,
        "case_id": case.pk,
        "affiliation_id": link.pk,
        "method": method,
        "confirm_portal": True,
        "seen": read.copy_review(actor, case.pk, link.pk, method).seen,
    }


def add(actor, case, link, method="portal"):
    return delivery.add_copy(**selection(actor, case, link, method))


def withdrawal(actor, recipient):
    return {
        "actor": actor,
        "case_id": recipient.case_id,
        "recipient_id": recipient.pk,
        "reason": REASON,
        "seen": read.withdrawal_review(actor, recipient.case_id, recipient.pk).seen,
    }


def recording(actor, version, destination):
    return {
        "actor": actor,
        "version_id": version.pk,
        "destination_id": destination.pk,
        "sent_at": timezone.now(),
        "endpoint": ENDPOINT,
        "confirm_endpoint": True,
        "seen": read.manual_review(actor, version.pk, destination.pk).seen,
    }


def affiliation(actor, link, active):
    return update_affiliation(
        actor=actor,
        affiliation_id=link.pk,
        expected_revision=link.revision,
        reason=REASON,
        is_active=active,
    )


def test_selection_binds_person_organization_site_method_actor_and_case(
    accessioner, supervisor, drafted, another_case, link
):
    org = ClinicianAffiliation.objects.create(clinician=link.clinician, client=link.client)
    review = read.copy_review(accessioner, drafted.pk, link.pk, "portal")
    party = review.party
    assert party.clinician_name == link.clinician.display_name
    assert (party.client_name, party.site_name, party.method_label) == (
        link.client.name,
        link.site.name,
        "Portal",
    )
    assert len(review.seen) == 64 and party.clinician_name not in review.seen
    options = selection(accessioner, drafted, link)
    for wrong in (
        {"confirm_portal": False},
        {"confirm_portal": 1},
        {"actor": supervisor},
        {"case_id": another_case.pk},
        {"affiliation_id": org.pk},
        {"method": "fax"},
        {"seen": ""},
        {"seen": "x" * 64},
        {"method": "email"},
        {"method": "interface"},
    ):
        with pytest.raises(ValidationError):
            delivery.add_copy(**(options | wrong))
    assert not CopyRecipient.objects.exists()
    row = delivery.add_copy(**options)
    assert row.added_by_id == accessioner.pk and row.patient_id == drafted.patient_id
    assert row.affiliation_revision == link.revision
    assert read.open_portal_copies().get() == row
    assert not read.signed_portal_copies().exists()
    with pytest.raises(ValidationError, match="already receives"):
        delivery.add_copy(**options)
    add(accessioner, drafted, link, "print")
    add(supervisor, drafted, link, "fax")
    whole = add(supervisor, drafted, org)
    assert whole.site_id is None and whole.site_name == ""
    assert set(read.open_portal_copies().values_list("site_id", flat=True)) == {None, link.site_id}
    assert len(read.copy_recipients(accessioner, drafted.pk)) == 4
    event = AuditEvent.objects.get(action="case.copy_added", after__recipient=row.pk)
    assert (event.actor, event.object_type, event.object_id) == (
        accessioner,
        "cases.case",
        str(drafted.pk),
    )
    assert event.after == {"recipient": row.pk, "affiliation": link.pk, "method": "portal"}
    drafted.refresh_from_db()
    assert (
        drafted.client_id != link.client_id and drafted.ordering_clinician_id != link.clinician_id
    )


def test_only_current_staff_keepers_can_read_select_or_record(
    make_user, link, accessioner, drafted, signer, billing, renderer
):
    portal = make_user("synthetic-portal", "supervisor", client=link.client)
    inactive = make_user("synthetic-inactive", "client_services")
    stale = selection(inactive, drafted, link)
    User.objects.filter(pk=inactive.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        delivery.add_copy(**stale)
    options = selection(accessioner, drafted, link)
    for user in (inactive, billing, portal, signer):
        with pytest.raises(PermissionDenied):
            delivery.add_copy(**(options | {"actor": user}))
        with pytest.raises(PermissionDenied):
            read.active_affiliations(user)
        with pytest.raises(PermissionDenied):
            read.copy_review(user, drafted.pk, link.pk, "print")
        with pytest.raises(PermissionDenied):
            read.copy_recipients(user, drafted.pk)
        with pytest.raises(PermissionDenied):
            read.pending_versions(user)
    row = delivery.add_copy(**options)
    add(accessioner, drafted, link, "print")
    version = sign(signer, drafted)
    destination = ReportDestination.objects.get(method="print")
    record = recording(accessioner, version, destination)
    end = withdrawal(accessioner, row)
    for user in (inactive, billing, portal, signer):
        with pytest.raises(PermissionDenied):
            read.delivery_destinations(user, version.pk)
        with pytest.raises(PermissionDenied):
            read.manual_review(user, version.pk, destination.pk)
        with pytest.raises(PermissionDenied):
            delivery.record_delivery(**(record | {"actor": user}))
        with pytest.raises(PermissionDenied):
            delivery.withdraw_copy(**(end | {"actor": user}))
    accessioner.groups.clear()
    with pytest.raises(PermissionDenied):
        delivery.record_delivery(**record)
    assert not ManualDelivery.objects.exists() and not CopyWithdrawal.objects.exists()


@pytest.mark.parametrize("record", ["client", "site", "clinician", "affiliation"])
def test_all_linked_records_must_be_active(record, link, accessioner, drafted, supervisor, signer):
    held = add(accessioner, drafted, link)
    pending = selection(accessioner, drafted, link, "fax")
    directory = link if record == "affiliation" else getattr(link, record)
    directory.is_active = False
    directory.revision += 1
    directory.save(update_fields=["is_active", "revision"])
    assert not read.active_affiliations(accessioner).filter(pk=link.pk).exists()
    assert not read.open_portal_copies().exists()
    with pytest.raises(ValidationError):
        delivery.add_copy(**pending)
    assert copies.INVALID_COPY in signing_blockers(signer, drafted.pk)
    preview = preview_content(signer, drafted.pk)
    assert not preview.destinations[0].valid and copies.INVALID_COPY in preview.blockers
    with pytest.raises(ValidationError) as refusal:
        sign(signer, drafted, seen=preview.seen)
    assert refusal.value.code == "invalid_copy" and nothing_signed()
    delivery.withdraw_copy(**withdrawal(supervisor, held))
    assert not signing_blockers(signer, drafted.pk)


def test_ending_and_restoring_a_link_demands_a_new_selection(
    accessioner, supervisor, link, drafted, signer
):
    active = add(accessioner, drafted, link)
    old = withdrawal(accessioner, active)
    before = seen_by(signer, drafted)
    ended = affiliation(supervisor, link, False)
    new_site = ClientSite.objects.create(client=link.client, name="Example West")
    elsewhere = ClinicianAffiliation.objects.create(
        clinician=link.clinician, client=link.client, site=new_site
    )
    assert not read.open_portal_copies().exists()
    restored = affiliation(supervisor, ended, True)
    assert not read.open_portal_copies().exists()
    with pytest.raises(ValidationError) as refused:
        sign(signer, drafted, seen=before)
    assert refused.value.code == "changed" and nothing_signed()
    with pytest.raises(ValidationError):
        delivery.withdraw_copy(**old)
    with pytest.raises(ValidationError):
        delivery.withdraw_copy(**(withdrawal(accessioner, active) | {"reason": "  "}))
    delivery.withdraw_copy(**withdrawal(accessioner, active))
    new = add(accessioner, drafted, restored)
    assert read.open_portal_copies().get() == new
    assert new.affiliation_id != elsewhere.pk
    previous, current = read.copy_recipients(accessioner, drafted.pk)
    assert not previous.can_withdraw and previous.reason == REASON
    assert current.can_withdraw and current.valid


def test_add_then_withdraw_and_a_directory_change_undone_still_invalidate_preview(
    accessioner, link, drafted, signer, supervisor
):
    before = seen_by(signer, drafted)
    add_page = selection(accessioner, drafted, link, "print")
    row = add(accessioner, drafted, link)
    delivery.withdraw_copy(**withdrawal(accessioner, row))
    with pytest.raises(ValidationError):
        delivery.add_copy(**add_page)
    with pytest.raises(ValidationError) as refusal:
        sign(signer, drafted, seen=before)
    assert refusal.value.code == "changed"
    add(accessioner, drafted, link)
    before = seen_by(signer, drafted)
    add_page = selection(accessioner, drafted, link, "fax")
    site = link.site
    for name in ("Changed example office", site.name):
        site = update_site(
            actor=supervisor,
            site_id=site.pk,
            expected_revision=site.revision,
            reason=REASON,
            name=name,
        )
    with pytest.raises(ValidationError):
        delivery.add_copy(**add_page)
    with pytest.raises(ValidationError) as refusal:
        sign(signer, drafted, seen=before)
    assert refusal.value.code == "changed" and nothing_signed()


def test_correcting_ordering_site_does_not_transfer_a_copy(accessioner, link, drafted, clinic_site):
    row = add(accessioner, drafted, link)
    before = selection(accessioner, drafted, link, "print")
    issued.correct_case(
        actor=accessioner,
        case_id=drafted.pk,
        reason=REASON,
        **details_of(drafted, site=clinic_site.pk),
    )
    with pytest.raises(ValidationError):
        delivery.add_copy(**before)
    assert read.open_portal_copies().get() == row
    assert row.site_id == link.site_id != clinic_site.pk


@pytest.mark.parametrize("move", [True, False])
def test_moving_even_back_again_or_cancelling_ends_every_method(
    move, accessioner, supervisor, link, drafted, female
):
    for method in DeliveryMethod.values:
        add(accessioner, drafted, link, method)
    if move:
        other = create_patient(
            actor=supervisor, sex=female, family_name="Zzmoved", birth_date=date(1980, 2, 1)
        )
        change = issued.move_case(
            actor=supervisor,
            case_id=drafted.pk,
            to_patient=other.pk,
            reason=REASON,
        )
        issued.move_case(
            actor=supervisor, case_id=drafted.pk, to_patient=drafted.patient_id, reason=REASON
        )
    else:
        change = issued.cancel_case(actor=accessioner, case_id=drafted.pk, reason=REASON)
    assert not read.open_portal_copies().exists()
    assert (
        CopyWithdrawal.objects.filter(
            withdrawn_by=supervisor if move else accessioner, withdrawn_at=change.recorded_at
        ).count()
        == 3
    )
    assert all(
        not row.can_withdraw and row.reason for row in read.copy_recipients(accessioner, drafted.pk)
    )
    if move:
        assert add(accessioner, drafted, link) == read.open_portal_copies().get()
    else:
        with pytest.raises(Case.DoesNotExist):
            read.copy_review(accessioner, drafted.pk, link.pk, "portal")


def test_frozen_scope_survives_directory_changes_and_withdrawal_preserves_the_document(
    accessioner, supervisor, link, drafted, signer, renderer
):
    row = add(accessioner, drafted, link)
    old = seen_by(signer, drafted)
    # Even a directory write that misses its revision cannot change the name the signer saw.
    Clinician.objects.filter(pk=link.clinician_id).update(given_names="Qqchanged")
    with pytest.raises(ValidationError) as refusal:
        sign(signer, drafted, seen=old)
    assert refusal.value.code == "changed" and nothing_signed()
    stale_withdrawal = withdrawal(accessioner, row)
    before = selection(accessioner, drafted, link, "print")
    new = update_clinician(
        actor=supervisor,
        clinician_id=link.clinician_id,
        expected_revision=link.clinician.revision,
        reason=REASON,
        given_names="Qqnew",
    )
    preview = preview_content(signer, drafted.pk)
    assert preview.destinations[0].party.clinician_name == new.display_name
    assert new.display_name not in str(preview.content)
    version = sign(signer, drafted, seen=preview.seen)
    issued_bytes = bytes(ReportFile.objects.with_pdf().get().pdf)
    document = ReportVersion.objects.with_content().get().content
    assert new.display_name not in document
    event = AuditEvent.objects.get(action="report.signed_out")
    assert event.after["destinations"] == [ReportDestination.objects.get().pk]
    assert new.family_name not in str(event.after)
    assert not read.open_portal_copies().exists()
    assert not read.pending_versions(accessioner).exists()
    assert read.portal_pairs(version.pk) == {(link.client_id, link.site_id)}
    with pytest.raises(ValidationError):
        delivery.add_copy(**before)
    with pytest.raises(ValidationError):
        delivery.withdraw_copy(**stale_withdrawal)
    affiliation(supervisor, link, False)
    update_site(
        actor=supervisor,
        site_id=link.site_id,
        expected_revision=link.site.revision,
        name="Different display name",
        reason=REASON,
    )
    assert read.portal_pairs(version.pk) == {(link.client_id, link.site_id)}
    (destination,) = read.delivery_destinations(accessioner, version.pk)
    assert destination.party == preview.destinations[0].party and not destination.valid
    end = delivery.withdraw_copy(**withdrawal(accessioner, row))
    assert end.withdrawn_by == accessioner and end.reason == REASON
    assert not read.portal_pairs(version.pk)
    assert read.delivery_destinations(accessioner, version.pk)[0].withdrawn
    assert ReportDestination.objects.get().site_name == link.site.name
    assert bytes(ReportFile.objects.with_pdf().get().pdf) == issued_bytes
    assert ReportVersion.objects.with_content().get().content == document


def test_one_portal_withdrawal_leaves_another_for_the_same_site(
    accessioner, link, drafted, signer, renderer
):
    other = ClinicianAffiliation.objects.create(
        client=link.client, site=link.site, clinician=Clinician.objects.create(family_name="Zzmore")
    )
    left = add(accessioner, drafted, link)
    right = add(accessioner, drafted, other)
    version = sign(signer, drafted)
    delivery.withdraw_copy(**withdrawal(accessioner, left))
    assert read.portal_pairs(version.pk) == {(link.client_id, link.site_id)}
    assert read.signed_portal_copies().get().recipient == right


@pytest.mark.parametrize("failure", ["notice", "incomplete"])
def test_no_signature_without_every_destination_and_the_outbox(
    failure, monkeypatch, accessioner, link, drafted, signer, renderer
):
    add(accessioner, drafted, link)
    add(accessioner, drafted, link, "print")
    if failure == "notice":

        def broken(version_id):
            assert read.portal_pairs(version_id) == {(link.client_id, link.site_id)}
            assert ReportDestination.objects.count() == 2
            raise RuntimeError("Synthetic outbox failure")

        monkeypatch.setattr(services.report_notices, "record_notices", broken)
        with pytest.raises(RuntimeError, match="Synthetic outbox failure"):
            sign(signer, drafted)
    else:
        freeze = copies.freeze
        monkeypatch.setattr(copies, "freeze", lambda version, rows: freeze(version, rows[:1]))
        with pytest.raises(ValidationError) as refusal:
            sign(signer, drafted)
        assert refusal.value.code == "refused"
    assert nothing_signed() and not ReportDestination.objects.exists()
    assert CopyRecipient.objects.count() == 2


@pytest.fixture
def mixed(accessioner, link, drafted, signer, renderer):
    for method in DeliveryMethod.values:
        add(accessioner, drafted, link, method)
    version = sign(signer, drafted)
    portal, printed, fax = read.delivery_destinations(accessioner, version.pk)
    assert [row.party.method for row in (portal, printed, fax)] == DeliveryMethod.values
    return version, portal, printed, fax


def test_partial_delivery_is_one_waiting_version_and_a_void_reopens_it(
    accessioner, supervisor, mixed, link
):
    version, portal, printed, fax = mixed
    waiting = read.pending_versions(accessioner)
    assert list(waiting.values_list("pk", flat=True)) == [version.pk]
    assert not portal.pending and printed.pending and fax.pending
    request = recording(accessioner, version, printed)
    first = delivery.record_delivery(**request, sender_id=supervisor.pk)
    assert first.sender == supervisor and first.sender_name == supervisor.username
    assert first.sender_roles == "Laboratory supervisor"
    assert first.recorded_by == accessioner and first.recorded_by_name == accessioner.username
    assert first.recorded_by_roles == "Accessioning and client services"
    assert version.signed_at <= first.sent_at == request["sent_at"] <= first.recorded_at
    assert list(waiting.values_list("pk", flat=True)) == [version.pk]
    assert [row.pending for row in read.delivery_destinations(accessioner, version.pk)] == [
        False,
        False,
        True,
    ]
    with pytest.raises(ValidationError):
        delivery.record_delivery(**request)
    with pytest.raises(ValidationError):
        delivery.record_delivery(**recording(accessioner, version, printed))
    sent = recording(accessioner, version, fax) | {"endpoint": "Example fax extension 971"}
    second = delivery.record_delivery(**sent)
    assert second.sender == accessioner and not waiting.exists()
    correction = recording(accessioner, version, fax) | {
        "supersedes_id": second.pk,
        "reason": REASON,
        "endpoint": "Example fax extension 972",
    }
    with pytest.raises(ValidationError):
        delivery.record_delivery(**(correction | {"reason": ""}))
    with pytest.raises(ValidationError):
        delivery.record_delivery(**(correction | {"supersedes_id": first.pk}))
    with pytest.raises(ValidationError):
        delivery.record_delivery(**(correction | {"confirm_endpoint": False}))
    changed = delivery.record_delivery(**correction)
    assert changed.supersedes_id == second.pk and not waiting.exists()
    void = {
        "actor": supervisor,
        "version_id": version.pk,
        "destination_id": fax.pk,
        "seen": read.manual_review(supervisor, version.pk, fax.pk).seen,
        "supersedes_id": changed.pk,
        "reason": REASON,
    }
    with pytest.raises(ValidationError):
        delivery.void_delivery(**(void | {"reason": " "}))
    voided = delivery.void_delivery(**void)
    assert voided.voided and voided.sent_at is None and voided.sender_id is None
    assert list(waiting.values_list("pk", flat=True)) == [version.pk]
    delivery.record_delivery(
        **recording(accessioner, version, fax),
        supersedes_id=voided.pk,
        reason=REASON,
    )
    assert not waiting.exists()
    details = read.delivery_destinations(supervisor, version.pk)
    assert [entry.voided for entry in details[2].history] == [False, False, True, False]
    assert details[2].history[0].endpoint == sent["endpoint"]
    assert details[2].history[2].recorded_by_id == supervisor.pk
    events = AuditEvent.objects.filter(action__startswith="report.delivery_")
    assert events.count() == 5
    assert {event.object_type for event in events} == {"reports.reportversion"}
    assert {event.object_id for event in events} == {str(version.pk)}
    assert events.get(action="report.delivery_voided").actor == supervisor
    payload = str(list(events.values("before", "after", "reason")))
    for value in (ENDPOINT, sent["endpoint"], link.clinician.family_name, link.site.name):
        assert value not in payload


def test_only_active_staff_sender_exact_version_recipient_and_valid_time(
    accessioner, make_user, mixed, link, supervisor, drafted
):
    version, portal, printed, fax = mixed
    viewer = make_user("example-portal-sender", client=link.client)
    no_role = make_user("example-no-role")
    former = make_user("former-sender", "client_services", is_active=False)
    request = recording(accessioner, version, printed)
    for invalid in (
        {"destination_id": portal.pk},
        {"destination_id": fax.pk},
        {"version_id": version.pk + 1},
        {"sender_id": viewer.pk},
        {"sender_id": no_role.pk},
        {"sender_id": former.pk},
        {"sender_id": True},
        {"sender_id": 2**63},
        {"actor": supervisor},
        {"sent_at": version.signed_at - timedelta(microseconds=1)},
        {"sent_at": timezone.now() + timedelta(hours=2)},
        {"sent_at": timezone.now().replace(tzinfo=None)},
        {"sent_at": "now"},
        {"endpoint": " "},
        {"endpoint": "\x00"},
        {"endpoint": "a" * 1001},
        {"confirm_endpoint": 1},
        {"seen": None},
    ):
        with pytest.raises(ValidationError):
            delivery.record_delivery(**(request | invalid))
    assert not ManualDelivery.objects.exists()
    assert read.pending_versions(supervisor).count() == 1
    with pytest.raises(CopyRecipient.DoesNotExist):
        read.withdrawal_review(accessioner, drafted.pk, printed.recipient_id)
    update_clinician(
        actor=supervisor,
        clinician_id=link.clinician_id,
        expected_revision=link.clinician.revision,
        reason=REASON,
        fax="Invented fax 568",
    )
    with pytest.raises(ValidationError):
        delivery.record_delivery(**request)
    fresh = recording(accessioner, version, printed)
    delivery.record_delivery(**(fresh | {"sent_at": version.signed_at}))
    assert ManualDelivery.objects.get().sent_at == version.signed_at


def test_every_write_rolls_back_with_its_audit(
    accessioner, drafted, link, signer, monkeypatch, renderer
):
    def fail(**kwargs):
        raise RuntimeError("Synthetic failure")

    with monkeypatch.context() as patch:
        patch.setattr(delivery, "record_event", fail)
        with pytest.raises(RuntimeError):
            add(accessioner, drafted, link)
    assert not CopyRecipient.objects.exists()
    row = add(accessioner, drafted, link)
    add(accessioner, drafted, link, "print")
    with monkeypatch.context() as patch:
        patch.setattr(delivery, "record_event", fail)
        with pytest.raises(RuntimeError):
            delivery.withdraw_copy(**withdrawal(accessioner, row))
        with pytest.raises(RuntimeError):
            issued.cancel_case(actor=accessioner, case_id=drafted.pk, reason=REASON)
    assert not CopyWithdrawal.objects.exists()
    assert read.open_portal_copies().get() == row
    version = sign(signer, drafted)
    destination = ReportDestination.objects.get(method="print")
    monkeypatch.setattr(delivery, "record_event", fail)
    with pytest.raises(RuntimeError):
        delivery.record_delivery(**recording(accessioner, version, destination))
    assert not ManualDelivery.objects.exists()
    assert read.pending_versions(accessioner).count() == 1


def test_database_keeps_histories_and_refuses_cross_destination_or_portal_records(
    mixed, accessioner
):
    version, portal, printed, fax = mixed
    first = delivery.record_delivery(**recording(accessioner, version, printed))
    delivery.withdraw_copy(
        **withdrawal(accessioner, CopyRecipient.objects.get(pk=portal.recipient_id))
    )
    for model in (CopyRecipient, CopyWithdrawal, ReportDestination, ManualDelivery):
        pk = model.objects.order_by("pk").values_list("pk", flat=True).first()
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            model.objects.filter(pk=pk).update(id=pk)
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            model.objects.filter(pk=pk)._raw_delete("default")
        assert model.objects.filter(pk=pk).exists()
    for changes in (
        {"destination_id": portal.pk},
        {"destination_id": fax.pk, "supersedes_id": first.pk, "reason": REASON},
        {"destination_id": fax.pk, "sent_at": version.signed_at - timedelta(seconds=1)},
        {"destination_id": printed.pk},
    ):
        duplicate = ManualDelivery.objects.get(pk=first.pk)
        duplicate.pk = None
        for name, value in changes.items():
            setattr(duplicate, name, value)
        with pytest.raises(IntegrityError), transaction.atomic():
            duplicate.save(force_insert=True)
    with pytest.raises(IntegrityError), transaction.atomic():
        CopyWithdrawal.objects.create(
            recipient_id=printed.recipient_id,
            withdrawn_by=accessioner,
            withdrawn_at=timezone.now(),
            reason=REASON,
        )


@pytest.mark.django_db(transaction=True)
def test_upgrading_existing_version_keeps_every_byte_and_reversing_keeps_designations(
    signer, drafted, accessioner, link, another_case, renderer
):
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    from django.db.migrations.recorder import MigrationRecorder

    installed = set(MigrationRecorder(connection).applied_migrations())
    version = sign(signer, drafted)
    original = ReportVersion.objects.with_content().get().content
    pdf = bytes(ReportFile.objects.with_pdf().get().pdf)
    previous = ("reports", "0005_report_version_signed_at")
    try:
        MigrationExecutor(connection).migrate([previous])
        assert CopyRecipient._meta.db_table not in connection.introspection.table_names()
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
    assert set(MigrationRecorder(connection).applied_migrations()) == installed
    assert read.delivery_destinations(accessioner, version.pk) == ()
    assert not read.pending_versions(accessioner).exists()
    assert ReportVersion.objects.with_content().get().content == original
    assert bytes(ReportFile.objects.with_pdf().get().pdf) == pdf
    recipient = add(accessioner, another_case, link)
    try:
        with pytest.raises(DatabaseError, match="Keep the delivery history"):
            MigrationExecutor(connection).migrate([previous])
        assert ("reports", "0007_delivery_history") in MigrationRecorder(
            connection
        ).applied_migrations()
        assert read.open_portal_copies().get() == recipient
    finally:
        # Later migrations can reverse before 0007 protects the delivery history.
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
    assert set(MigrationRecorder(connection).applied_migrations()) == installed
    assert read.open_portal_copies().get() == recipient
    assert ReportVersion.objects.with_content().get().content == original
    assert bytes(ReportFile.objects.with_pdf().get().pdf) == pdf


@pytest.mark.django_db(transaction=True)
def test_writes_refuse_a_stale_snapshot(mixed, link, another_case, accessioner):
    from django.db import connection

    version, portal, printed, _ = mixed
    actions = (
        (delivery.add_copy, selection(accessioner, another_case, link)),
        (
            delivery.withdraw_copy,
            withdrawal(accessioner, CopyRecipient.objects.get(pk=portal.recipient_id)),
        ),
        (delivery.record_delivery, recording(accessioner, version, printed)),
    )
    for action, options in actions:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            with pytest.raises(ValidationError, match="READ COMMITTED"):
                action(**options)
    assert not ManualDelivery.objects.exists()
    assert read.signed_portal_copies().count() == 1 and not read.open_portal_copies().exists()


@pytest.mark.django_db(transaction=True)
def test_two_staff_attempts_leave_one_ordered_record(accessioner, supervisor, mixed):
    from reports.tests.test_concurrency import race

    version, _, printed, _ = mixed
    first = recording(accessioner, version, printed)
    second = recording(supervisor, version, printed)
    outcomes = race(
        [
            lambda: delivery.record_delivery(**first),
            lambda: delivery.record_delivery(**second),
        ]
    )
    assert sorted(kind for kind, _ in outcomes) == ["ok", "refused"]
    assert ManualDelivery.objects.count() == 1
    assert AuditEvent.objects.filter(action="report.delivery_recorded").count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["affiliation", "addition", "withdrawal"])
def test_signer_waits_for_copy_changes_and_rechecks_after_the_lock(
    change, accessioner, supervisor, drafted, signer, link, renderer
):
    from concurrent.futures import ThreadPoolExecutor

    from reports.tests.test_review_round1_handoffs import (
        WAIT,
        backend_pid,
        sign_claim,
        submit,
        wait_for_block,
    )

    if change != "addition":
        recipient = add(accessioner, drafted, link)
    claim = seen_by(signer, drafted)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "affiliation":
                affiliation(supervisor, link, False)
            elif change == "withdrawal":
                delivery.withdraw_copy(**withdrawal(accessioner, recipient))
            else:
                add(accessioner, drafted, link)
            worker, attempt = submit(pool, sign_claim, signer, drafted, claim)
            wait_for_block(worker, backend_pid(), attempt)
        with pytest.raises(ValidationError) as refused:
            attempt.result(timeout=WAIT)
        assert refused.value.code == "changed"
    assert nothing_signed() and not ReportDestination.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_withdrawal_waits_for_a_notice_already_holding_the_case(mixed, accessioner, drafted):
    from concurrent.futures import ThreadPoolExecutor

    from jobs.locks import share_lock
    from reports.tests.test_review_round1_handoffs import (
        WAIT,
        backend_pid,
        submit,
        wait_for_block,
    )

    version, portal, _, _ = mixed
    data = withdrawal(accessioner, CopyRecipient.objects.get(pk=portal.recipient_id))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            share_lock(Case, [drafted.pk], nowait=True)
            worker, attempt = submit(pool, lambda: delivery.withdraw_copy(**data))
            wait_for_block(worker, backend_pid(), attempt)
            assert read.portal_pairs(version.pk)
        attempt.result(timeout=WAIT)
    assert not read.portal_pairs(version.pk)


def test_patient_correction_invalidates_private_copy_evidence(
    accessioner, supervisor, drafted, patient, link
):
    """Only the patient revision participates in the evidence. No names travel with it."""
    from patients.services import update_patient

    recipient = add(accessioner, drafted, link)
    request = selection(accessioner, drafted, link, "fax")
    removal = withdrawal(accessioner, recipient)
    changed_name = "Zzsyntheticcorrection"
    update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        reason=REASON,
        family_name=changed_name,
    )
    review = read.copy_review(accessioner, drafted.pk, link.pk, "fax")
    withdrawal_page = read.withdrawal_review(accessioner, drafted.pk, recipient.pk)
    assert review.seen != request["seen"] and withdrawal_page.seen != removal["seen"]
    rendered = str((request["seen"], removal["seen"], review, withdrawal_page))
    for value in (
        patient.family_name,
        patient.given_names,
        changed_name,
        patient.birth_date.isoformat(),
    ):
        assert value not in rendered
    for action, old in ((delivery.add_copy, request), (delivery.withdraw_copy, removal)):
        with pytest.raises(ValidationError) as refusal:
            action(**old)
        assert refusal.value.code == "changed"
    assert read.open_portal_copies().get() == recipient
    delivery.withdraw_copy(**(removal | {"seen": withdrawal_page.seen}))
    assert not read.open_portal_copies().exists()


def test_pending_selector_counts_each_version_once_with_constant_queries(
    accessioner, accession_args, signer, link
):
    from django.db import connection
    from django.db.models import Count, Min
    from django.test.utils import CaptureQueriesContext

    from histology.tests.helpers import accession_case
    from reports.tests.test_database import insert_file, insert_version

    def issue():
        case = accession_case(actor=accessioner, **accession_args())
        for method in ("print", "fax"):
            add(accessioner, case, link, method)
        # The database test's synthetic signed bundle keeps this scaling test independent
        # of rendering speed. Record real, complete destinations for each version.
        version_id, _ = insert_version(case, signer, at=delivery._now())
        insert_file(version_id)
        copies.freeze(ReportVersion(pk=version_id), copies.for_signing(case.pk))
        return version_id

    def measured(expected):
        with CaptureQueriesContext(connection) as queries:
            waiting = read.pending_versions(accessioner)
            metrics = waiting.aggregate(total=Count("pk"), oldest=Min("signed_at"))
            linked = list(waiting.values_list("pk", "signed_at"))
        assert metrics == {"total": len(expected), "oldest": linked[0][1]}
        assert [pk for pk, _ in linked] == expected
        return len(queries)

    first = issue()
    one = measured([first])
    assert measured([first, *(issue() for _ in range(39))]) == one


@pytest.mark.django_db(transaction=True)
def test_sender_deactivation_queued_first_is_seen_before_recording(accessioner, supervisor, mixed):
    from concurrent.futures import ThreadPoolExecutor

    from reports.tests.test_review_round1_handoffs import (
        WAIT,
        backend_pid,
        submit,
        wait_for_block,
    )

    version, _, printed, _ = mixed
    request = recording(accessioner, version, printed) | {"sender_id": supervisor.pk}
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            supervisor.is_active = False
            supervisor.save(update_fields=["is_active"])
            worker, attempt = submit(pool, lambda: delivery.record_delivery(**request))
            wait_for_block(worker, backend_pid(), attempt)
        with pytest.raises(ValidationError, match="active laboratory staff"):
            attempt.result(timeout=WAIT)
    assert not ManualDelivery.objects.exists()


def test_storage_refuses_duplicate_selections_and_wrong_parties(
    accessioner, link, drafted, another_case, clinic_site, signer, renderer
):
    row = add(accessioner, drafted, link)
    for changes in (
        {},
        {"case_id": another_case.pk, "site_id": clinic_site.pk},
        {"case_id": another_case.pk, "affiliation_revision": link.revision + 1},
        {"case_id": another_case.pk, "clinician_name": "Zzwrong"},
    ):
        candidate = CopyRecipient.objects.get(pk=row.pk)
        candidate.pk = None
        for key, value in changes.items():
            setattr(candidate, key, value)
        with pytest.raises(IntegrityError), transaction.atomic():
            candidate.save(force_insert=True)
    version = sign(signer, drafted)
    row = add(accessioner, another_case, link)
    with pytest.raises(IntegrityError), transaction.atomic():
        ReportDestination.objects.create(
            version_id=version.pk, recipient=row, **vars(copies.frozen_party(row))
        )
    assert ReportDestination.objects.count() == 1
