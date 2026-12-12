"""A signature binds the signer, their current factors and the copy instructions."""

from dataclasses import replace

import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from accounts.models import SignInEvent, SignInFactor, User
from accounts.tests.test_confirm_identity import code_for, with_authenticator, wrong_code
from core.audit import record_event
from core.models import AuditEvent, SignOff
from core.pdf import RenderError
from jobs.models import Notice
from jobs.tests.conftest import locmem as locmem
from reports import amendments, copies, delivery, services
from reports import delivery_selectors as read
from reports.models import AmendmentDraft, ReportDestination, ReportFile, ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import sign
from reports.tests.test_amendment_release import opening, review
from reports.tests.test_copy_notices import reader
from reports.tests.test_delivery import add, affiliation, recording
from reports.tests.test_delivery import link as link
from reports.tests.test_delivery import mixed as mixed

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]


def unchanged():
    assert (
        ReportVersion.objects.count() == ReportFile.objects.count() == SignOff.objects.count() == 1
    )
    assert AmendmentDraft.objects.filter(target__replaced_by__isnull=True).count() == 1
    assert not AuditEvent.objects.filter(action=services.AMENDMENT_ACTION).exists()


@pytest.mark.confirmation
@pytest.mark.django_db(transaction=True)
def test_factor_failures_remain_and_only_a_valid_authenticator_code_can_sign(signer, drafted):
    first = sign(signer, drafted)
    secret = with_authenticator(signer)
    saved(signer, drafted, first)
    shown = review(signer, drafted, first)
    assert shown.asks_code
    for field, options in (
        ("password", {"password": ""}),
        ("otp", {}),
        ("password", {"password": "wrong-example", "otp": wrong_code(secret)}),
        ("otp", {"otp": wrong_code(secret)}),
    ):
        with pytest.raises(ValidationError) as refused:
            amendment(signer, drafted, first, seen=shown.seen, **options)
        assert set(refused.value.message_dict) == {field}
        unchanged()
    failures = SignInEvent.objects.filter(
        user=signer, kind=SignInEvent.Kind.REAUTHENTICATION_FAILED
    )
    assert set(failures.values_list("factor", flat=True)) == {
        SignInFactor.PASSWORD,
        SignInFactor.SECOND_FACTOR,
    }
    assert amendment(signer, drafted, first, seen=shown.seen, otp=code_for(secret)).sequence == 2


@pytest.mark.confirmation
@pytest.mark.django_db(transaction=True)
def test_recovery_code_remains_spent_after_the_renderer_fails(signer, drafted, monkeypatch):
    first = sign(signer, drafted)
    with_authenticator(signer)
    used, valid, *_ = RecoveryCodes.activate(signer).get_unused_codes()
    saved(signer, drafted, first)
    shown = review(signer, drafted, first)

    def fail(document):
        raise RenderError("Synthetic private error.")

    with monkeypatch.context() as patch:
        patch.setattr(services, "render_pdf", fail)
        with pytest.raises(ValidationError) as refusal:
            amendment(signer, drafted, first, seen=shown.seen, otp=used)
        assert refusal.value.code == "not_rendered" and "private" not in str(refusal.value)
    unchanged()
    remaining = RecoveryCodes(
        Authenticator.objects.get(user=signer, type="recovery_codes")
    ).get_unused_codes()
    assert used not in remaining and valid in remaining
    assert amendment(signer, drafted, first, seen=shown.seen, otp=valid).sequence == 2


@pytest.mark.parametrize("change", ["role", "grant", "password", "authenticator", "name"])
def test_grants_and_factors_still_hold_after_the_case_lock(change, signer, drafted, monkeypatch):
    first = sign(signer, drafted)
    saved(signer, drafted, first)
    shown = review(signer, drafted, first)
    lock = amendments.lock_case_parts

    def changed(**kwargs):
        result = lock(**kwargs)
        if change == "role":
            signer.groups.clear()
        elif change == "grant":
            signer.user_permissions.clear()
        elif change == "password":
            signer.set_password("changed-example")
            signer.save(update_fields=["password"])
        elif change == "authenticator":
            with_authenticator(signer)
        else:
            for name in ("Example", signer.first_name):
                User.objects.filter(pk=signer.pk).update(first_name=name)
                record_event(actor=signer, action="account.updated", obj=signer, after={})
        return result

    monkeypatch.setattr(amendments, "lock_case_parts", changed)
    expected = PermissionDenied if change in ("role", "grant") else ValidationError
    with pytest.raises(expected) as denied:
        amendment(signer, drafted, first, seen=shown.seen)
    if expected is ValidationError:
        assert denied.value.code == ("changed" if change == "name" else "factors")
    unchanged()


@pytest.mark.django_db(transaction=True)
def test_use_read_committed_for_edits_and_a_separate_durable_signature(signer, drafted):
    first = sign(signer, drafted)
    options = opening(signer, drafted, first)
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            amendments.open_amendment(**options)
    saved(signer, drafted, first)
    shown = review(signer, drafted, first)
    with pytest.raises(RuntimeError), transaction.atomic():
        amendment(signer, drafted, first, seen=shown.seen)
    unchanged()


def test_reissue_uses_the_original_parties_but_no_prior_delivery_evidence(
    mixed, signer, drafted, accessioner, link, supervisor
):
    first, portal, printed, fax = mixed
    for destination in (printed, fax):
        delivery.record_delivery(**recording(accessioner, first, destination))
    saved(signer, drafted, first)
    before = review(signer, drafted, first)
    affiliation(supervisor, link, False)
    with pytest.raises(ValidationError) as refusal:
        amendment(signer, drafted, first, seen=before.seen)
    assert refusal.value.code == "changed"
    current = review(signer, drafted, first)
    assert all(not row.valid for row in current.destinations)
    assert [row.party for row in current.destinations] == [d.party for d in (portal, printed, fax)]
    issue = amendment(signer, drafted, first, seen=current.seen)
    destinations = read.delivery_destinations(accessioner, issue.pk)
    assert [row.party for row in destinations] == [row.party for row in current.destinations]
    assert [row.pending for row in destinations] == [False, True, True]
    assert all(not row.history for row in destinations)
    assert read.pending_versions(accessioner).get().pk == issue.pk


@pytest.mark.usefixtures("locmem")
@pytest.mark.parametrize("fault", ["audit", "outbox", "missing", "redirected"])
def test_the_entire_release_rolls_back_without_erasing_the_draft(
    fault,
    accessioner,
    link,
    signer,
    drafted,
    monkeypatch,
    caplog,
    django_capture_on_commit_callbacks,
):
    recipient = reader(link.client, "synthetic-recipient", link.site)
    add(accessioner, drafted, link)
    first = sign(signer, drafted)
    saved(signer, drafted, first)
    shown = review(signer, drafted, first)
    freeze, record = copies.freeze, services.report_notices.record_notices

    def bad_audit(**kwargs):
        assert kwargs["action"] == services.AMENDMENT_ACTION
        assert ReportDestination.objects.count() == 2
        raise RuntimeError("Synthetic audit failure.")

    def bad_outbox(version_id):
        record(version_id)
        notice = Notice.objects.get(recipient=recipient, object_id=version_id)
        assert notice.reference == drafted.number and notice.data == {}
        assert AuditEvent.objects.filter(action=services.AMENDMENT_ACTION).exists()
        raise RuntimeError("Synthetic notification failure.")

    def rerouted(version, selections):
        party = replace(selections[0].party, client_name="Private example")
        return freeze(version, [replace(selections[0], party=party)])

    if fault == "audit":
        monkeypatch.setattr(services, "record_event", bad_audit)
    elif fault == "outbox":
        monkeypatch.setattr(services.report_notices, "record_notices", bad_outbox)
    elif fault == "missing":
        monkeypatch.setattr(copies, "freeze", lambda version, selections: [])
    else:
        monkeypatch.setattr(copies, "freeze", rerouted)
    expected = RuntimeError if fault in {"audit", "outbox"} else ValidationError
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        with pytest.raises(expected) as refused:
            amendment(signer, drafted, first, seen=shown.seen)
    if expected is ValidationError:
        assert refused.value.code == "refused"
        assert (
            "reports_version_has_destinations" in caplog.text
            if fault == "missing"
            else "reports_destination_valid" in caplog.text
        )
    unchanged()
    assert Notice.objects.get(recipient=recipient).object_id == first.pk
    assert ReportDestination.objects.count() == 1
    assert not callbacks
    assert "Private example" not in caplog.text and shown.reason not in caplog.text
