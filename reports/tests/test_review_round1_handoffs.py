"""Independent sign-out, rollback and handoff checks using synthetic records and real services
(review round 1, the reviewer's module adopted; SO07: a directory edit undone still counts)."""

import json
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event
from time import monotonic, sleep

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, transaction

from accounts.models import User
from cases.status import status_of
from clients.models import Client
from clients.services import update_client
from core.models import AuditEvent, SignOff
from emergency import access
from emergency import services as emergency
from emergency.tests.conftest import grant_emergency, lab_settings, user_with_emergency  # noqa: F401
from reports import seen, services
from reports.models import Report, ReportFile, ReportVersion
from reports.tests.conftest import nothing_signed, seen_by, sign
from signout.tests.diagnosis_helpers import change

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("renderer")]

WAIT = 25


def backend_pid():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]


def submit(pool, func, *args):
    """Identify the worker's PostgreSQL connection before it enters the real service."""
    ready = Queue()

    def run():
        try:
            ready.put(backend_pid())
            return func(*args)
        finally:
            connections.close_all()

    future = pool.submit(run)
    return ready.get(timeout=WAIT), future


def wait_for_block(worker_pid, holder_pid, future):
    """Prove the worker is waiting for this transaction before letting it finish."""
    deadline = monotonic() + WAIT
    while monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_blocking_pids(%s)", [worker_pid])
            if holder_pid in cursor.fetchone()[0]:
                return
        if future.done():
            future.result()
            pytest.fail("The worker finished before the transaction released its lock.")
        sleep(0.02)
    pytest.fail("The worker did not wait on the transaction holding the row.")


def sign_claim(person, case, claim):
    return sign(User.objects.get(pk=person.pk), case, seen=claim)


@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
def test_signing_waits_for_the_outcome_of_account_deactivation(drafted, signer, commit):
    original = seen_by(signer, drafted)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            signer.is_active = False
            signer.save(update_fields=["is_active"])
            pid, attempt = submit(pool, sign_claim, signer, drafted, original)
            wait_for_block(pid, backend_pid(), attempt)
            if not commit:
                transaction.set_rollback(True)
        if commit:
            with pytest.raises((PermissionDenied, ValidationError)):
                attempt.result(timeout=WAIT)
            assert nothing_signed()
        else:
            version = attempt.result(timeout=WAIT)
            assert version.signed_by_pk == signer.pk and ReportVersion.objects.count() == 1


def rename(supervisor, org, name):
    return update_client(
        actor=supervisor,
        client_id=org.pk,
        expected_revision=org.revision,
        reason="Synthetic directory correction.",
        name=name,
    )


def report_body(number):
    version = ReportVersion.objects.with_content().get(number=number)
    return json.loads(version.content)


def start_use(user, case, settings):
    return emergency.start(
        actor=User.objects.get(pk=user.pk),
        case_id=case.pk,
        reason=settings.reasons[0],
        explanation="Synthetic on-call request.",
        settings_revision=settings.revision,
    )


@pytest.mark.parametrize("commit", [True, False], ids=["committed-update", "rolled-back-update"])
def test_signer_waits_for_directory_edit_after_reviewing_corrected_diagnosis(
    drafted, signer, supervisor, commit
):
    first = seen_by(signer, drafted)
    row = drafted.diagnoses.order_by("pk").first()
    revised = change(
        signer,
        row,
        list(row.links.filter(released_in=None).values_list("part_id", flat=True)),
        "Revised synthetic wording",
        microscopic=row.microscopic,
        comment=row.comment,
    )
    second = seen_by(signer, drafted)
    assert {"history", "content"} == set(seen.read(first).differences(seen.read(second)))
    with pytest.raises(ValidationError) as stale:
        sign(signer, drafted, seen=first)
    assert stale.value.messages == [services.CHANGED]
    assert nothing_signed()

    org = Client.objects.get(pk=drafted.client_id)
    original = org.name
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            rename(supervisor, org, "Example Creek Laboratory")
            worker, attempt = submit(pool, sign_claim, signer, drafted, second)
            wait_for_block(worker, backend_pid(), attempt)
            if not commit:
                transaction.set_rollback(True)
        if commit:
            with pytest.raises(ValidationError) as changed:
                attempt.result(timeout=WAIT)
            assert changed.value.messages == [services.CHANGED]
            assert nothing_signed()
            latest = seen_by(signer, drafted)
            # The client's revision moved on, and the name it prints with it.
            assert seen.read(second).differences(seen.read(latest)) == ["sources", "content"]
            signed = sign(signer, drafted, seen=latest)
        else:
            signed = attempt.result(timeout=WAIT)

    body = report_body(signed.number)
    assert body["client"]["name"] == ("Example Creek Laboratory" if commit else original)
    assert body["diagnoses"][0]["diagnosis"] == revised.text
    assert status_of(signer, drafted) == "signed_out"


def test_reverted_displayed_client_name_is_handled_as_the_changed_notice_describes(
    drafted, signer, supervisor
):
    """The Changed notice says a change to report details that was undone still counts."""
    initial_claim = seen_by(signer, drafted)
    org = Client.objects.get(pk=drafted.client_id)
    original = org.name
    renamed = rename(supervisor, org, "Example Marsh Practice")
    different_claim = seen_by(signer, drafted)
    restored = rename(supervisor, renamed, original)
    assert restored.revision == org.revision + 2
    final_claim = seen_by(signer, drafted)
    assert seen.read(initial_claim).content == seen.read(final_claim).content
    with pytest.raises(ValidationError) as different:
        sign(signer, drafted, seen=different_claim)
    assert different.value.messages == [services.CHANGED]
    with pytest.raises(ValidationError) as reverted:
        sign(signer, drafted, seen=initial_claim)
    assert reverted.value.messages == [services.CHANGED]
    assert nothing_signed()
    signed = sign(signer, drafted, seen=final_claim)
    assert report_body(signed.number)["client"]["name"] == original


@pytest.mark.parametrize("first", ["emergency", "sign-out"])
def test_emergency_start_and_signature_in_both_commit_orders(
    first,
    drafted,
    signer,
    user_with_emergency,  # noqa: F811
    lab_settings,  # noqa: F811
    monkeypatch,
):
    claim = seen_by(signer, drafted)
    holding, release = Event(), Event()
    with ThreadPoolExecutor(max_workers=2) as pool:
        if first == "emergency":
            with transaction.atomic():
                use = start_use(user_with_emergency, drafted, lab_settings)
                worker, signature = submit(pool, sign_claim, signer, drafted, claim)
                wait_for_block(worker, backend_pid(), signature)
            result = signature.result(timeout=WAIT)
        else:
            original_render = services.render_pdf

            def pause_render(content):
                holding.set()
                assert release.wait(timeout=WAIT)
                return original_render(content)

            monkeypatch.setattr(services, "render_pdf", pause_render)
            sign_pid, signature = submit(pool, sign_claim, signer, drafted, claim)
            try:
                assert holding.wait(timeout=WAIT)
                worker, starting = submit(
                    pool, start_use, user_with_emergency, drafted, lab_settings
                )
                wait_for_block(worker, sign_pid, starting)
            finally:
                release.set()
            result = signature.result(timeout=WAIT)
            use = starting.result(timeout=WAIT)
    assert result.number == f"{drafted.number}-R1"
    assert status_of(signer, drafted) == "signed_out"
    assert access.use_in_force(user_with_emergency, drafted.pk).pk == use.pk
    emergency.end(actor=user_with_emergency, use_id=use.pk)
    assert access.use_in_force(user_with_emergency, drafted.pk) is None
    assert AuditEvent.objects.filter(action=services.AUDIT_ACTION).count() == 1
    assert ReportVersion.objects.get().signed_by_id == signer.pk


def test_signature_waiting_behind_late_failure_can_issue_the_original_once(
    drafted, signer, monkeypatch
):
    """The first caller fails after writing its audit and passing the deferred database rules."""
    claim = seen_by(signer, drafted)
    staged, release = Event(), Event()
    failed_ids = []
    facts_by_pk = services.facts_by_pk

    def facts_after_writing(pk, user):
        facts = facts_by_pk(pk, user)
        if not staged.is_set():
            assert ReportFile.objects.filter(version_id=pk).exists()
            version = ReportVersion.objects.get(pk=pk)
            assert SignOff.objects.filter(pk=version.signoff_id, record_id=pk).exists()
            assert AuditEvent.objects.filter(
                action=services.AUDIT_ACTION, object_id=str(pk)
            ).exists()
            failed_ids.append((version.report_id, version.pk, version.signoff_id))
            staged.set()
            assert release.wait(timeout=WAIT)
            raise RuntimeError("Synthetic interruption before commit.")
        return facts

    monkeypatch.setattr(services, "facts_by_pk", facts_after_writing)
    with ThreadPoolExecutor(max_workers=2) as pool:
        holder, first = submit(pool, sign_claim, signer, drafted, claim)
        try:
            assert staged.wait(timeout=WAIT)
            assert nothing_signed()
            worker, retry = submit(pool, sign_claim, signer, drafted, claim)
            wait_for_block(worker, holder, retry)
        finally:
            release.set()
        with pytest.raises(RuntimeError, match="Synthetic interruption before commit"):
            first.result(timeout=WAIT)
        signed = retry.result(timeout=WAIT)

    failed_report, failed_version, failed_signoff = failed_ids[0]
    assert not Report.objects.filter(pk=failed_report).exists()
    assert not ReportVersion.objects.filter(pk=failed_version).exists()
    assert not ReportFile.objects.filter(version_id=failed_version).exists()
    assert not SignOff.objects.filter(pk=failed_signoff).exists()
    assert not AuditEvent.objects.filter(
        action=services.AUDIT_ACTION, object_id=str(failed_version)
    ).exists()
    version = ReportVersion.objects.get(number=signed.number)
    assert (version.sequence, version.report.case_id) == (1, drafted.pk)
    assert ReportFile.objects.count() == SignOff.objects.count() == 1
    assert AuditEvent.objects.get(action=services.AUDIT_ACTION).object_id == str(version.pk)
