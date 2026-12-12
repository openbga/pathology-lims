"""An addition reissues current destinations without reopening or rerouting any earlier copy."""

from dataclasses import replace
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from clients.services import update_site
from core.models import AuditEvent, SignOff
from jobs.models import Notice
from jobs.tests.conftest import locmem as locmem
from reports import copies, delivery, services
from reports import delivery_selectors as read
from reports.models import (
    CopyWithdrawal,
    ManualDelivery,
    ReportDestination,
    ReportFile,
    ReportVersion,
)
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import sign
from reports.tests.test_addendum_database import raw_addendum
from reports.tests.test_copy_notices import reader
from reports.tests.test_delivery import ENDPOINT, REASON, add, affiliation, recording, withdrawal
from reports.tests.test_delivery import link as link
from reports.tests.test_delivery import mixed as mixed

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf", "locmem")]


def review(signer, case, target):
    return services.preview_addendum(signer, case.pk, target.pk, text="Additional findings.")


def test_a_directory_change_cannot_strand_or_redirect_an_issued_copy(
    mixed, accessioner, supervisor, signer, link, drafted
):
    first, portal, printed, fax = mixed
    before = review(signer, drafted, first)
    affiliation(supervisor, link, False)
    update_site(
        actor=supervisor,
        site_id=link.site_id,
        expected_revision=link.site.revision,
        name="New synthetic destination",
        reason=REASON,
    )
    with pytest.raises(ValidationError) as refused:
        addendum(signer, drafted, first, seen=before.seen)
    assert refused.value.code == "changed"
    after = review(signer, drafted, first)
    assert all(not selection.valid for selection in after.destinations)
    original_parties = [(row.recipient_id, row.party) for row in (portal, printed, fax)]
    assert [(s.recipient_id, s.party) for s in after.destinations] == original_parties
    issued = addendum(signer, drafted, first, seen=after.seen)
    later = read.delivery_destinations(accessioner, issued.pk)
    assert all(not row.valid for row in later)
    assert [(row.recipient_id, row.party) for row in later] == original_parties
    assert read.portal_pairs(issued.pk) == {(link.client_id, link.site_id)}
    event = AuditEvent.objects.get(action=services.ADDENDUM_ACTION)
    assert event.after["destinations"] == [row.pk for row in later]
    assert portal.party.clinician_name not in str(event.after)
    assert portal.party.site_name not in str(event.after)
    assert event.after["supplements"] == first.pk


def test_each_addendum_starts_its_own_pending_delivery_with_no_endpoint(
    mixed, accessioner, signer, drafted
):
    first, _, printed, fax = mixed
    for destination in (printed, fax):
        delivery.record_delivery(**recording(accessioner, first, destination))
    assert not read.pending_versions(accessioner).exists()
    second = addendum(signer, drafted, first)
    third = addendum(signer, drafted, second)
    pending = read.pending_versions(accessioner)
    assert set(pending.values_list("pk", flat=True)) == {second.pk, third.pk}
    _, later_print, later_fax = read.delivery_destinations(accessioner, second.pk)
    assert later_print.pk != printed.pk and later_fax.pk != fax.pk
    assert later_print.history == later_fax.history == ()
    assert later_print.pending and later_fax.pending
    assert ENDPOINT not in ReportVersion.objects.with_content().get(pk=second.pk).content
    with pytest.raises(ValidationError):
        delivery.record_delivery(
            **(recording(accessioner, second, later_print) | {"destination_id": printed.pk})
        )
    assert ManualDelivery.objects.count() == 2
    for destination in (later_print, later_fax):
        delivery.record_delivery(**recording(accessioner, second, destination))
    assert pending.get().pk == third.pk
    assert len(read.delivery_destinations(accessioner, first.pk)[1].history) == 1


def test_withdrawal_review_binds_the_latest_issue_and_ends_the_route_for_every_version(
    mixed, accessioner, signer, drafted, monkeypatch
):
    first, portal, _, _ = mixed
    selected = ReportDestination.objects.get(pk=portal.pk).recipient
    stale = withdrawal(accessioner, selected)
    second = addendum(signer, drafted, first)
    with pytest.raises(ValidationError) as refusal:
        delivery.withdraw_copy(**stale)
    assert refusal.value.code == "changed"
    assert not CopyWithdrawal.objects.exists()
    old_preview = review(signer, drafted, first)
    monkeypatch.setattr(delivery, "_now", lambda: first.signed_at - timedelta(minutes=1))
    withdrawal_row = delivery.withdraw_copy(**withdrawal(accessioner, selected))
    assert withdrawal_row.withdrawn_at == second.signed_at
    assert not read.portal_pairs(first.pk) and not read.portal_pairs(second.pk)
    with pytest.raises(ValidationError) as refusal:
        addendum(signer, drafted, first, seen=old_preview.seen)
    assert refusal.value.code == "changed"
    assert ReportVersion.objects.count() == 2
    third = addendum(signer, drafted, first)
    assert ReportDestination.objects.filter(recipient=selected).count() == 2
    assert [row.party.method for row in read.delivery_destinations(accessioner, third.pk)] == [
        "print",
        "fax",
    ]


@pytest.mark.parametrize("failure", ["outbox", "audit", "incomplete", "redirect"])
def test_a_release_failure_rolls_back_every_new_row_including_the_notice(
    failure,
    accessioner,
    link,
    signer,
    drafted,
    monkeypatch,
    caplog,
    django_capture_on_commit_callbacks,
):
    recipient = reader(link.client, "synthetic-copied", link.site)
    add(accessioner, drafted, link)
    add(accessioner, drafted, link, "print")
    first = sign(signer, drafted)
    original_notice = Notice.objects.get(recipient=recipient)
    assert original_notice.object_id == first.pk
    record = services.report_notices.record_notices
    freeze = copies.freeze

    def broken_outbox(version_id):
        record(version_id)
        assert Notice.objects.filter(object_id=version_id, recipient=recipient).exists()
        assert AuditEvent.objects.filter(action=services.ADDENDUM_ACTION).exists()
        raise RuntimeError("Synthetic recording failure.")

    def broken_audit(**kwargs):
        assert kwargs["action"] == services.ADDENDUM_ACTION
        assert ReportDestination.objects.count() == 4
        raise RuntimeError("Synthetic recording failure.")

    def wrong_party(version, rows):
        party = replace(rows[0].party, site_name="Synthetic rerouting")
        return freeze(version, [replace(rows[0], party=party), *rows[1:]])

    if failure == "outbox":
        monkeypatch.setattr(services.report_notices, "record_notices", broken_outbox)
    elif failure == "audit":
        monkeypatch.setattr(services, "record_event", broken_audit)
    elif failure == "incomplete":
        monkeypatch.setattr(copies, "freeze", lambda version, rows: freeze(version, rows[:1]))
    else:
        monkeypatch.setattr(copies, "freeze", wrong_party)
    expected = RuntimeError if failure in {"outbox", "audit"} else ValidationError
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        with pytest.raises(expected) as refusal:
            addendum(signer, drafted, first, text="Example addendum narrative.")
    if expected is ValidationError:
        assert refusal.value.code == "refused"
        constraint = (
            "reports_version_has_destinations"
            if failure == "incomplete"
            else "reports_destination_valid"
        )
        assert f"rule={constraint}" in caplog.text
    for value in ("Example addendum narrative.", "Synthetic rerouting", link.site.name):
        assert value not in caplog.text
    assert callbacks == []
    assert (
        ReportVersion.objects.count() == ReportFile.objects.count() == SignOff.objects.count() == 1
    )
    assert ReportDestination.objects.count() == 2
    assert Notice.objects.get(recipient=recipient) == original_notice
    assert not AuditEvent.objects.filter(action=services.ADDENDUM_ACTION).exists()


def test_the_database_refuses_to_restore_a_withdrawn_portal_destination(
    accessioner, link, signer, drafted
):
    recipient = add(accessioner, drafted, link)
    first = sign(signer, drafted)
    destination = ReportDestination.objects.get()
    delivery.withdraw_copy(**withdrawal(accessioner, recipient))
    original = ReportVersion.objects.with_content().get(pk=first.pk)
    with pytest.raises(IntegrityError, match="current selection"), transaction.atomic():
        next_id = raw_addendum(original, signer)
        ReportDestination.objects.create(
            version_id=next_id, recipient=recipient, **vars(copies.frozen_party(destination))
        )
    assert ReportVersion.objects.count() == 1
    assert ReportDestination.objects.get() == destination
