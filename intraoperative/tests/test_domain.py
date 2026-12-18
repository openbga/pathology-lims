"""Attributed receipts, preliminary facts and reviews on synthetic local surgical cases."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import SIGN_OUT_CAPABILITY
from core.models import AuditEvent
from intraoperative import selectors, services
from intraoperative.models import Correlation, Entry, Kind, Outcome, Receipt, Result
from intraoperative.tests.factories import conversation, correlation, receipt, result
from reports.tests.addenda import synthetic_pdf as synthetic_pdf

pytestmark = pytest.mark.django_db
REASON = "Reviewed the synthetic record."


def ready(case, signer):
    with connection.cursor() as cursor:
        cursor.execute("SELECT intraoperative_ready(%s, %s)", [case.pk, signer.pk])
        return cursor.fetchone()[0]


def test_pending_receipt_and_repeated_entries(drafted, accessioner, supervisor, signer, billing):
    initial = receipt(accessioner, drafted, received_by_id=supervisor.pk)
    assert initial.entry.number == 1 and initial.recorded_by == accessioner
    assert initial.received_by == supervisor and initial.received_at == drafted.received_at
    assert not ready(drafted, signer)
    report = result(signer, initial)
    assert not ready(drafted, signer)
    review = correlation(signer, report)
    assert ready(drafted, signer)
    assert review.diagnosis_revision.parts == "A"
    repeat = receipt(signer, drafted, initial.entry.part)
    assert repeat.entry.number == 2 and not ready(drafted, signer)
    history = selectors.history(billing, drafted.pk)[1]
    assert history[0]["reported"] and history[0]["result"] is None
    assert history[0]["correlation"] is None and report.preliminary not in repr(history)
    assert not history[1]["reported"]
    services.void(
        actor=accessioner,
        case_id=drafted.pk,
        entry_id=repeat.entry_id,
        reason=REASON,
        seen=selectors.review(accessioner, drafted.pk, "void", repeat.entry_id).seen,
    )
    assert ready(drafted, signer)
    assert AuditEvent.objects.filter(action__startswith="intraoperative.").count() == 5


def test_frozen_material_and_ended_grant(slide_case, signer, pathologist):
    case, slide = slide_case
    saved = receipt(signer, case, kind=Kind.FROZEN)
    report = result(signer, saved, block_ids=[slide.block_id], slide_ids=[slide.pk])
    correlation(signer, report)
    assert ready(case, signer)
    assert not ready(case, pathologist)
    assert selectors.frozen_block_ids(pathologist, case.pk) == {slide.block_id}
    history = selectors.history(signer, case.pk)[1][0]
    assert [m["identifier"] for m in history["result"]["materials"]] == ["A1", "A1-1"]
    CapabilityEnd.objects.create(
        user=signer,
        permission=signer.user_permissions.get(codename=SIGN_OUT_CAPABILITY),
        ends_at=timezone.now() - timedelta(days=1),
    )
    assert not ready(case, signer)
    with pytest.raises(PermissionDenied):
        selectors.review(signer, case.pk, "correlate", saved.entry_id)


def test_receipt_limits_before_and_after_corrections(drafted, signer, supervisor, billing):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    earliest = drafted.received_at
    for invalid in (
        None,
        "bad",
        earliest.replace(tzinfo=None),
        earliest - timedelta(microseconds=1),
        timezone.now() + timedelta(days=1),
        datetime(2026, 3, 8, 2, 30, tzinfo=ZoneInfo("America/New_York")),
    ):
        with pytest.raises(ValidationError):
            receipt(signer, drafted, received_at=invalid)
    for invalid in (None, -1, True, "1", 2**63):
        with pytest.raises(ValidationError):
            receipt(signer, drafted, received_by_id=invalid)
    with pytest.raises(ValidationError):
        receipt(supervisor, drafted, kind="unknown")
    assert not Entry.objects.exists()
    initial = receipt(supervisor, drafted, received_by_id=billing.pk)
    shown = selectors.review(supervisor, drafted.pk, "correct", initial.entry_id)
    fields = {
        "actor": supervisor,
        "seen": shown.seen,
        "entry_id": initial.entry_id,
        "case_id": drafted.pk,
        "kind": Kind.GROSS,
        "received_at": earliest,
        "received_by_id": billing.pk,
        "reason": REASON,
    }
    for update in (
        {},
        {"kind": Kind.TOUCH, "reason": " \t"},
        {"received_at": earliest - timedelta(microseconds=1)},
        {"received_at": initial.recorded_at + timedelta(microseconds=1)},
    ):
        with pytest.raises(ValidationError):
            services.correct(**(fields | update))
    corrected = services.correct(**(fields | {"received_at": initial.recorded_at}))
    assert corrected.supersedes == initial and corrected.revision == 2
    assert Receipt.objects.count() == 2
    with pytest.raises(ValidationError, match="changed"):
        services.correct(**(fields | {"kind": Kind.FROZEN}))
    with pytest.raises(ValidationError):
        services.void(
            actor=supervisor,
            case_id=drafted.pk,
            entry_id=initial.entry_id,
            reason=" ",
            seen=selectors.review(supervisor, drafted.pk, "void", initial.entry_id).seen,
        )


def test_role_boundaries_and_private_history(
    drafted, signer, supervisor, accessioner, assistant, pathologist, billing, clinic, make_user
):
    from accounts.models import User
    from jobs.models import Notice

    admin = make_user("sample-admin", "admin")
    portal = make_user("sample-portal", "pathologist", client=clinic)
    root = make_user("sample-root", is_superuser=True, is_staff=True)
    stale = make_user("sample-stale", "supervisor")
    User.objects.filter(pk=stale.pk).update(is_active=False)
    for person in (portal, root, stale):
        for method in (selectors.history, selectors.summary, selectors.frozen_block_ids):
            with pytest.raises(PermissionDenied):
                method(person, drafted.pk)
    for person in (portal, root, stale, assistant, pathologist, billing):
        with pytest.raises(PermissionDenied):
            receipt(person, drafted)
    pending = receipt(admin, drafted, received_by_id=billing.pk)
    call = conversation(accessioner, drafted, speaker_id=pathologist.pk)
    seen = selectors.review(signer, drafted.pk, "result", pending.entry_id).seen
    fields = {
        "entry_id": pending.entry_id,
        "case_id": drafted.pk,
        "seen": seen,
        "call_id": call.pk,
        "preliminary": "Private synthetic preliminary entry.",
    }
    for person in (admin, supervisor, pathologist, accessioner, assistant, billing, portal):
        with pytest.raises(PermissionDenied):
            services.record_result(actor=person, **fields)
    reported = services.record_result(actor=signer, **fields)
    assert reported.recorded_by == signer and reported.call.recorded_by == accessioner
    assert reported.call.speaker == pathologist
    reviewer = correlation(signer, reported)
    assert reviewer.recorded_by == signer
    for person in (admin, supervisor, pathologist, accessioner, assistant, billing, portal):
        with pytest.raises(PermissionDenied):
            selectors.review(person, drafted.pk, "correlate", pending.entry_id)
    ordinary = selectors.history(billing, drafted.pk)[1][0]
    assert not ordinary["results"] and not ordinary["correlations"]
    assert "reason" not in ordinary["receipt"]
    draft = selectors.history(assistant, drafted.pk)[1][0]
    assert draft["result"]["preliminary"] == reported.preliminary
    assert draft["result"]["call"] is None and "call_id" not in draft["result"]
    assert call.recipient_name not in repr(draft) and call.message not in repr(draft)
    audited = AuditEvent.objects.get(action="intraoperative.reported")
    assert audited.after["preliminary"] == reported.preliminary
    assert audited.actor == signer and audited.object_id == str(reported.pk)
    for private in (call.recipient_name, call.message, signer.username, pathologist.username):
        assert private not in str(audited.after)
    assert not {"patient", "patient_id", "recipient", "recipient_name"} & audited.after.keys()
    assert not Notice.objects.exists()


def test_ordinary_and_finding_conversations_require_fresh_confirmation(
    drafted, signer, supervisor, accessioner, billing, another_case, clinic
):
    from reports import calls
    from reports.tests.test_amendment_contacts import person
    from reports.tests.test_call_history import raising, voiding

    start = drafted.received_at + timedelta(minutes=1)
    saved = receipt(accessioner, drafted, received_at=start)
    before = conversation(signer, drafted, occurred_at=start - timedelta(microseconds=1))
    contact = conversation(signer, drafted, contact_id=person(clinic).pk, occurred_at=start)
    speaker = conversation(signer, drafted, speaker_id=billing.pk, occurred_at=start)
    other = conversation(signer, another_case)
    flag = calls.raise_finding(**raising(signer, drafted))
    original = conversation(
        accessioner,
        drafted,
        speaker_id=signer.pk,
        finding_id=flag.pk,
        occurred_at=flag.recorded_at,
        read_back=True,
    )
    shown = selectors.review(signer, drafted.pk, "result", saved.entry_id)
    assert [row["pk"] for row in shown.calls] == [original.pk]
    for refused in (before.pk, contact.pk, speaker.pk, other.pk, flag.pk, None, True):
        with pytest.raises(ValidationError):
            result(signer, saved, call_id=refused)
    recorded = result(signer, saved, call_id=original.pk)
    review = correlation(signer, recorded)
    assert ready(drafted, signer)
    old = selectors.review(signer, drafted.pk, "result", saved.entry_id).seen
    revised = conversation(
        signer,
        drafted,
        supersedes_id=original.pk,
        reason=REASON,
        finding_id=flag.pk,
        occurred_at=flag.recorded_at,
        read_back=False,
    )
    assert not ready(drafted, signer)
    shown = selectors.history(signer, drafted.pk)[1][0]
    assert shown["result"]["call"]["read_back"] is True
    assert not shown["result"]["call_current"] and not shown["can_correlate"]
    for changes in ({"seen": old, "reason": REASON}, {"reason": ""}):
        with pytest.raises(ValidationError):
            result(signer, saved, call_id=revised.pk, **changes)
    confirmed = result(signer, saved, call_id=revised.pk, reason=REASON)
    assert confirmed.supersedes == recorded and not ready(drafted, signer)
    renewed = correlation(signer, confirmed, reason=REASON)
    assert renewed.supersedes == review and ready(drafted, signer)
    calls.void_call(**voiding(supervisor, revised))
    assert not ready(drafted, signer)
    replacement = conversation(signer, drafted, occurred_at=start)
    assert not ready(drafted, signer)
    relinked = result(signer, saved, call_id=replacement.pk, reason=REASON)
    correlation(signer, relinked, reason=REASON)
    assert ready(drafted, signer)
    assert Result.objects.count() == 3
    assert Correlation.objects.count() == 3


def test_rolls_back_receipt_result_and_review_together_with_each_audit(
    drafted, signer, monkeypatch
):
    def fail(**_):
        raise RuntimeError("Synthetic audit failure")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        with pytest.raises(RuntimeError, match="audit failure"):
            receipt(signer, drafted)
    assert not Entry.objects.exists() and not Receipt.objects.exists()
    saved = receipt(signer, drafted)
    call = conversation(signer, drafted)
    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        with pytest.raises(RuntimeError, match="audit failure"):
            result(signer, saved, call_id=call.pk)
    assert not Result.objects.exists()
    reported = result(signer, saved, call_id=call.pk)
    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError, match="audit failure"):
        correlation(signer, reported)
    assert not Correlation.objects.exists()


def test_four_explicit_outcomes_no_defaults_and_reasoned_replacements(drafted, signer):
    reported = result(signer, receipt(signer, drafted))
    for outcome in ("", "unknown", True, None):
        with pytest.raises(ValidationError):
            correlation(signer, reported, outcome=outcome)
    first = correlation(signer, reported, outcome=Outcome.AGREEMENT)
    with pytest.raises(ValidationError):
        correlation(signer, reported, outcome=Outcome.AGREEMENT, reason=REASON)
    with pytest.raises(ValidationError):
        correlation(signer, reported, outcome=Outcome.MINOR)
    previous = first
    for outcome in (Outcome.DEFERRED, Outcome.MINOR, Outcome.MAJOR):
        replacement = correlation(signer, reported, outcome=outcome, reason=REASON)
        assert replacement.supersedes == previous and ready(drafted, signer)
        previous = replacement
    assert list(Correlation.objects.values_list("outcome", flat=True)) == Outcome.values
    events = AuditEvent.objects.filter(action="intraoperative.correlation_corrected")
    assert events.count() == 3 and all(e.reason == REASON for e in events)


def test_first_signature_closes_an_open_receipt_form(drafted, signer, accessioner, synthetic_pdf):
    from cases.models import Case
    from reports.tests.conftest import sign

    prior = selectors.review(accessioner, drafted.pk, "receive")
    sign(signer, drafted)
    assert not selectors.summary(accessioner, drafted.pk)["can_receive"]
    with pytest.raises(Case.DoesNotExist):
        selectors.review(accessioner, drafted.pk, "receive")
    with pytest.raises(ValidationError):
        services.receive(
            actor=accessioner,
            case_id=drafted.pk,
            seen=prior.seen,
            part_id=prior.parts[0]["pk"],
            kind=Kind.GROSS,
            received_at=drafted.received_at,
            received_by_id=accessioner.pk,
        )
    assert not Entry.objects.exists()
