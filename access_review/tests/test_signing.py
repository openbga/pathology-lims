"""Signatures bind only the precise page displayed and commit with its audit event."""

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from threading import Barrier

import pytest
from django.core import signing
from django.core.cache import cache
from django.db import DatabaseError, connection, connections, transaction
from django.test import Client

from access_review import selectors, services
from access_review.models import Finding, WorkspaceVisit
from accounts.tests.test_confirm_identity import code_for, with_authenticator
from cases.tests.conftest import PASSWORD
from core import signoffs
from core.models import AccessKind, AccessRecord, AuditEvent, SignOff, SignOffMeaning
from emergency import access
from emergency import services as emergency
from emergency.models import EmergencyReview, EmergencyUse

from .test_activity import read
from .test_pages import main, url

pytestmark = [pytest.mark.django_db, pytest.mark.confirmation]
TEXT = "Checked the shift assignment against the access list.\nAll entries explained."


@pytest.fixture(autouse=True)
def fresh_limits(db):
    cache.clear()
    yield
    cache.clear()


def form_for(client, page):
    response = client.get(page)
    assert response.status_code == 200
    return (
        response.context["address"],
        {
            "findings": TEXT,
            "evidence": response.context["form"]["evidence"].value(),
            "confirm_password": PASSWORD,
        },
        response.context["facts"],
    )


@pytest.fixture
def issued(client, reader, patient):
    read(reader, patient)
    client.force_login(reader)
    return form_for(client, url("patient", patient.pk) + "?source=read")


def no_signature():
    assert not Finding.objects.exists()
    assert not SignOff.objects.filter(record_type="access_review.finding").exists()
    assert not AuditEvent.objects.filter(action=services.SIGNED).exists()


def test_exact_evidence_excludes_later_arrivals_and_own_visit(
    client, reader, patient, issued, supervisor, monkeypatch
):
    path, posted, facts = issued
    assert AccessRecord.objects.filter(kind=AccessKind.ACCESS).exists()
    read(supervisor, patient)
    saved = client.post(path, posted)
    finding = Finding.objects.get()
    detail = url("finding", finding.pk)
    assert saved.status_code == 302 and saved["Location"] == detail
    signature = finding.signature
    assert signature.meaning == SignOffMeaning.REVIEWED
    assert signature.signed_by_id == reader.pk and signature.request_ref == saved["X-Request-ID"]
    assert signature.record_id == finding.pk and signoffs.intact(signature)
    assert selectors.signed_facts(reader, finding) == {
        **facts,
        "findings": TEXT,
        "submission": str(finding.submission),
    }
    assert patient.family_name not in signature.content
    assert finding.rows == 1
    event = AuditEvent.objects.get(action=services.SIGNED)
    assert event.actor_id == reader.pk and event.object_id == str(finding.pk)
    assert event.request_ref == signature.request_ref
    assert event.after == {"number": finding.number, "entries": 1, "signature": signature.pk}
    assert event.before == {} and event.reason == ""
    assert TEXT not in str(dict(client.session))
    retry = client.post(path, posted)
    assert retry.status_code == 200 and services.DUPLICATE in retry.content.decode()
    assert Finding.objects.count() == 1
    response = client.get(detail)
    assert response.status_code == 200 and b"All entries explained." in response.content
    assert patient.family_name not in response.content.decode()
    assert b"Could not verify" not in main(response) and response.context["signature"] == signature
    assert AccessRecord.objects.filter(
        object_type="access_review.finding", object_id=str(finding.pk), account=reader
    ).exists()
    index = client.get(url("findings"), {"person": reader.pk})
    assert finding.number in index.content.decode()
    assert b"All entries explained." not in index.content
    invalid = client.get(url("findings") + "?person=1&person=2")
    assert invalid.context["filter_form"].errors and not invalid.context["page_obj"]
    assert (
        finding.number
        not in client.get(url("findings"), {"person": supervisor.pk}).content.decode()
    )
    monkeypatch.setattr(signoffs, "intact", lambda signature: False)
    withheld = client.get(detail)
    assert b"Could not verify" in main(withheld) and withheld.context["signature"] is None
    assert b"All entries explained." not in withheld.content


def test_required_text_and_fresh_password_are_never_taken_from_the_session(client, issued):
    path, posted, _ = issued
    for updates, field in [
        ({"findings": "  "}, "findings"),
        ({"findings": "a" * 4001}, "findings"),
        ({"confirm_password": ""}, "confirm_password"),
        ({"confirm_password": "invalid-choice-89167"}, "confirm_password"),
    ]:
        refused = client.post(path, posted | updates)
        assert refused.status_code == 200 and refused.context["form"].has_error(field)
        assert PASSWORD not in refused.content.decode()
        assert b"invalid-choice-89167" not in refused.content
        if field == "confirm_password":
            assert TEXT in refused.content.decode()
        assert TEXT not in str(dict(client.session))
        no_signature()


def test_second_factor_is_required_when_enrolled(client, reader, issued):
    path, posted, _ = issued
    secret = with_authenticator(reader)
    missing = client.post(path, posted)
    assert missing.status_code == 200 and missing.context["form"].has_error("confirm_code")
    no_signature()
    result = client.post(path, posted | {"confirm_code": code_for(secret)})
    assert result.status_code == 302 and Finding.objects.count() == 1


def test_filters_actor_integrity_and_expiry_are_bound_to_the_submission(
    client, reader, viewer, issued, monkeypatch
):
    path, posted, _ = issued
    changed = path.replace("sort=-time", "sort=time")
    assert changed != path
    bad = client.post(changed, posted)
    assert services.STALE in bad.content.decode()
    for evidence in ("", posted["evidence"] + "x", "x" * 17000):
        refused = client.post(path, posted | {"evidence": evidence})
        assert services.STALE in refused.content.decode()
    client.force_login(viewer)
    assert services.STALE in client.post(path, posted).content.decode()
    client.force_login(reader)
    monkeypatch.setattr(signing.TimestampSigner, "timestamp", lambda self: "1")
    old_path, old, _ = form_for(client, url("workspace"))
    expired = client.post(old_path, old)
    assert services.STALE in expired.content.decode()
    no_signature()


def test_lost_grant_during_confirmation_aborts_signing(
    client, reader, issued, monkeypatch, review_grant
):
    path, posted, _ = issued
    original = services._confirm

    def changed(*args):
        verified = original(*args)
        reader.user_permissions.remove(review_grant)
        return verified

    monkeypatch.setattr(services, "_confirm", changed)
    refused = client.post(path, posted)
    assert refused.status_code == 403
    assert TEXT not in refused.content.decode()
    no_signature()


def test_new_factor_after_confirmation_invalidates_signing(client, reader, issued, monkeypatch):
    path, posted, _ = issued
    original = services._confirm

    def changed(*args):
        verified = original(*args)
        with_authenticator(reader)
        return verified

    monkeypatch.setattr(services, "_confirm", changed)
    refused = client.post(path, posted)
    assert services.CHANGED in refused.content.decode() and TEXT in refused.content.decode()
    no_signature()


def test_changed_emergency_use_is_rechecked_and_review_remains_independent(
    client, reader, a_case, user_with_emergency, make_use
):
    use = make_use(user_with_emergency, a_case)
    client.force_login(reader)
    path, posted, _ = form_for(client, url("workspace") + "?source=emergency")
    emergency.end(actor=user_with_emergency, use_id=use.pk)
    refused = client.post(path, posted)
    assert refused.status_code == 200 and services.STALE in refused.content.decode()
    assert TEXT in refused.content.decode()
    no_signature()
    posted["evidence"] = refused.context["form"]["evidence"].value()
    assert client.post(path, posted).status_code == 302
    assert Finding.objects.count() == 1
    assert not EmergencyReview.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_use_expiring_while_signing_waits_for_the_lock_requires_a_new_review(
    client, reader, a_case, user_with_emergency, make_use, monkeypatch
):
    client.force_login(reader)
    deadline = access.decision_time() + timedelta(seconds=4)
    use = make_use(
        user_with_emergency,
        a_case,
        started_at=deadline - timedelta(minutes=30),
        ends_at=deadline,
    )
    path, posted, page = form_for(client, url("workspace") + "?source=emergency")
    assert page["rows"][0]["emergency"]["status"] == "In force until"
    ready = Queue()
    held = services._held_reviewer
    decisions = []
    decision_time = access.decision_time

    def observe_locks(*args):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid(), transaction_timestamp()")
            ready.put(cursor.fetchone())
        return held(*args)

    def observe_decision():
        decisions.append(decision_time())
        return decisions[-1]

    def submit():
        try:
            return client.post(path, posted)
        finally:
            connections.close_all()

    monkeypatch.setattr(services, "_held_reviewer", observe_locks)
    monkeypatch.setattr(access, "decision_time", observe_decision)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic(), connection.cursor() as cursor:
            EmergencyUse.objects.select_for_update().get(pk=use.pk)
            result = worker.submit(submit)
            peer, began = ready.get(timeout=15)
            assert began < deadline
            timeout = time.monotonic() + 15
            while True:
                cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [peer])
                if cursor.fetchone()[0]:
                    break
                assert time.monotonic() < timeout, "Expected signing to wait for this use"
                time.sleep(0.01)
            cursor.execute(
                "SELECT pg_sleep(GREATEST(0, EXTRACT(epoch FROM (%s - clock_timestamp()))))",
                [deadline + timedelta(milliseconds=10)],
            )
        refused = result.result(timeout=15)
    assert refused.status_code == 200 and services.STALE.encode() in main(refused)
    assert len(decisions) == 1 and decisions[0] >= deadline
    assert refused.context["facts"]["rows"][0]["emergency"]["status"] == "Time limit reached"
    no_signature()
    posted["evidence"] = refused.context["form"]["evidence"].value()
    assert client.post(path, posted).status_code == 302
    assert len(decisions) == 2 and Finding.objects.get().signature.signed_at == decisions[-1]


def test_history_is_append_only(client, issued):
    path, posted, _ = issued
    assert client.post(path, posted).status_code == 302
    for model in (WorkspaceVisit, Finding):
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            model.objects.all().update(rows=2)
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            model.objects.all().delete()


def test_audit_failure_rolls_back_both_sign_and_finding(client, issued, monkeypatch):
    path, posted, _ = issued

    def fail(**kwargs):
        raise RuntimeError("synthetic audit failure")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError, match="synthetic audit failure"):
        client.post(path, posted)
    no_signature()


@pytest.mark.django_db(transaction=True)
def test_racing_submissions_create_one_finding(reader, issued, monkeypatch):
    path, posted, _ = issued
    barrier = Barrier(2, timeout=15)
    original = services._write

    def both_ready(*args):
        barrier.wait()
        return original(*args)

    monkeypatch.setattr(services, "_write", both_ready)

    def submit(browser):
        try:
            response = browser.post(path, posted)
            return response.status_code, services.DUPLICATE in response.content.decode()
        finally:
            connections.close_all()

    browsers = [Client(), Client()]
    for browser in browsers:
        browser.force_login(reader)
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(submit, browsers))
    assert sorted(results) == [(200, True), (302, False)]
    assert Finding.objects.count() == 1
    assert SignOff.objects.filter(record_type="access_review.finding").count() == 1
    assert AuditEvent.objects.filter(action=services.SIGNED).count() == 1


def test_mixed_evidence_handles_audit_uuids_and_numeric_read_and_use_keys(
    client, reader, a_case, patient, user_with_emergency, make_use
):
    make_use(user_with_emergency, a_case)
    read(reader, patient)
    client.force_login(reader)
    path, posted, shown = form_for(client, url("workspace"))
    assert {entry["source"] for entry in shown["rows"]} == {"change", "read", "emergency"}
    assert client.post(path, posted).status_code == 302
    signed = selectors.signed_facts(reader, Finding.objects.get())
    assert signed["rows"] == shown["rows"]


def test_tampered_or_foreign_bindings_are_withheld(client, issued, reader):
    path, posted, _ = issued
    assert client.post(path, posted).status_code == 302
    finding = Finding.objects.get()
    finding.signature.record_type = "another.record"
    assert selectors.signed_facts(reader, finding) is None
    finding.refresh_from_db()
    finding.rows += 1
    assert selectors.signed_facts(reader, finding) is None
