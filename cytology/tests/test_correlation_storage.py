"""Direct database writes still require current signed evidence and an attributed decision."""

from datetime import timedelta

import pytest
from django.conf import settings
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import SIGN_OUT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY
from cases.tests.test_patient_merges import duplicate as duplicate
from core.models import AuditEvent
from core.signoffs import name_of
from cytology.correlation import _audit, record_review
from cytology.models import CorrelationReview
from histology.tests.conftest import he as he
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.gynecology_helpers import supervise

from .correlation_helpers import correlation_cases as correlation_cases
from .test_correlation import form
from .test_correlation import pair as pair

pytestmark = pytest.mark.django_db

VALID = "cytology_correlation_valid"
GRANT = "cytology_correlation_grant"
AUDIT = "cytology_correlation_audited"
TIME = "cytology_correlation_time"


def raw(user, pair, *, audit=None, **changes):
    left, right = pair
    values = dict(
        pk=100000,
        trigger_id=left.pk,
        trigger_source_id=left.pk,
        trigger_latest_id=left.pk,
        trigger_case_id=left.report.case_id,
        trigger_patient_id=left.report.case.patient_id,
        peer_id=right.pk,
        peer_source_id=right.pk,
        peer_latest_id=right.pk,
        peer_case_id=right.report.case_id,
        peer_patient_id=right.report.case.patient_id,
        recorded_by=user,
        recorder=name_of(user),
        kind="histology",
        number=1,
        outcome="agreement",
        zone=settings.TIME_ZONE,
    )
    row = CorrelationReview(**(values | changes))
    event = dict(
        actor=user,
        action=row._meta.label_lower,
        object_type=row._meta.label_lower,
        object_id=str(row.pk),
        after=_audit(row),
    )
    row.audit_event = AuditEvent.objects.create(**(event | (audit or {})))
    row.save(force_insert=True)
    return row


def refused(user, pair, *, rule=VALID, **changes):
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        raw(user, pair, **changes)
    assert error.value.__cause__.diag.constraint_name == rule


def test_direct_insert_binds_both_current_signed_sources_and_actors(
    signer, pair, supervisor, duplicate, correlation_cases
):
    left, right = pair
    stranger = correlation_cases.surgery(patient=duplicate)
    refused(signer, (left, stranger))
    refused(signer, (left, left))
    refused(signer, (right, left))
    refused(supervisor, pair, rule=GRANT)
    refused(signer, pair, rule=TIME, recorded_at=timezone.now() - timedelta(minutes=1))
    refused(signer, pair, rule=AUDIT, recorder="Someone else")
    for changed in (
        {"kind": "lookback"},
        {"trigger_patient_id": duplicate.pk},
        {"peer_patient_id": duplicate.pk},
        {"trigger_case_id": stranger.report.case_id},
        {"peer_case_id": left.report.case_id},
        {"peer_source_id": stranger.pk},
        {"trigger_latest_id": right.pk},
        {"number": 2},
        {"previous_id": 9},
        {"cause": "x" * 2001},
        {"reason": "No prior review."},
        {"outcome": "unknown"},
        {"outcome": "minor", "cause": "Example."},
        {"outcome": "major", "affects_care": False, "cause": "\u00a0"},
        {"outcome": "unrelated"},
        {"affects_care": False},
        {"reuse_draft": True},
        {"zone": "Bad/Zone"},
    ):
        refused(signer, pair, **changed)
    for audit in (
        {"actor": supervisor},
        {"object_type": "cases.case"},
        {"object_id": "5"},
        {"action": "different"},
        {"before": {"case": 1}},
        {"after": {"number": 1}},
        {"reason": "Private note."},
    ):
        refused(signer, pair, rule=AUDIT, audit=audit)
    assert not CorrelationReview.objects.exists()
    allowed = raw(signer, pair)
    assert allowed.audit_event.actor == signer and allowed.pk == 100000


def test_database_refuses_forks_no_op_and_rewrites(signer, pair):
    first = record_review(**form(signer, pair))
    next_entry = dict(number=2, previous_id=first.pk, reason="Example correction.")
    refused(signer, pair, **next_entry)
    refused(
        signer, pair, **(next_entry | {"outcome": "unrelated", "cause": "Example.", "reason": " "})
    )
    second = raw(signer, pair, **next_entry, outcome="unrelated", cause="Example.")
    refused(signer, pair, **next_entry, pk=100001, cause="Different note.")
    refused(signer, pair, number=3, previous_id=first.pk, reason="Try to branch.", pk=100002)
    assert second.previous_id == first.pk
    for operation in (
        "UPDATE cytology_correlationreview SET number=9",
        "DELETE FROM cytology_correlationreview",
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(operation)
    assert CorrelationReview.objects.count() == 2


def test_direct_impact_needs_the_right_current_draft_revision_and_signing_grant(
    signer, pair, supervisor
):
    left, right = pair
    draft = saved(signer, right.report.case, right)
    impact = dict(outcome="minor", cause="Example.", affects_care=True)
    opening = dict(draft_id=draft.draft_id, amendment_revision_id=draft.pk, reuse_draft=True)
    refused(signer, pair, **impact)
    refused(signer, pair, **opening)
    refused(signer, pair, **impact, **(opening | {"reuse_draft": False}))
    refused(signer, pair, **impact, **(opening | {"amendment_revision_id": draft.pk - 1}))
    refused(supervise(supervisor), pair, **impact, **opening, rule=GRANT)
    end = CapabilityEnd.objects.create(
        user=signer,
        permission=signer.user_permissions.get(codename=SIGN_OUT_CAPABILITY),
        ends_at=timezone.now() - timedelta(days=1),
    )
    refused(signer, pair, **impact, **opening, rule=GRANT)
    end.delete()
    add = addendum(signer, left.report.case, left)
    refused(signer, pair, **impact, **opening)
    new = amendment(signer, left.report.case, add)
    refused(signer, pair, **impact, **opening, trigger_latest_id=new.pk)
    allowed = raw(
        signer, pair, **impact, **opening, trigger_latest_id=new.pk, trigger_source_id=new.pk
    )
    assert allowed.draft_id == draft.draft_id


def test_supervision_expiry_uses_transaction_time_even_for_direct_writes(signer, pair):
    with connection.cursor() as cursor:
        cursor.execute("SELECT transaction_timestamp()")
        started = cursor.fetchone()[0]
    grant = CapabilityEnd.objects.create(
        user=signer,
        permission=signer.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY),
        ends_at=started,
    )
    refused(signer, pair, rule=GRANT)
    grant.ends_at = started + timedelta(microseconds=1)
    grant.save()
    assert raw(signer, pair).pk


def test_lookback_eligibility_and_the_affected_report_are_checked_again_in_storage(
    signer, correlation_cases
):
    from datetime import UTC, date, datetime

    old = correlation_cases.negative(
        received_at=datetime(2002, 5, 1, tzinfo=UTC), collected_on=date(2002, 4, 29)
    )
    left = correlation_cases.flagged()
    right = correlation_cases.negative()
    refused(signer, (left, old), kind="lookback")
    refused(signer, (left, right), kind="lookback", outcome="unrelated", cause="Example.")
    wrong = saved(signer, left.report.case, left)
    refused(
        signer,
        (left, right),
        kind="lookback",
        outcome="major",
        cause="Example.",
        affects_care=True,
        draft_id=wrong.draft_id,
        amendment_revision_id=wrong.pk,
        reuse_draft=True,
    )
    assert raw(signer, (left, right), kind="lookback").peer == right


@pytest.mark.django_db(transaction=True)
def test_a_committed_opening_cannot_be_claimed_as_part_of_another_transaction(signer, pair):
    from reports import amendments
    from reports.tests.test_amendment_release import opening

    peer = pair[1]
    draft = amendments.open_amendment(**opening(signer, peer.report.case, peer))
    revision = draft.revisions.get()
    data = dict(
        outcome="major",
        cause="Example discrepancy.",
        affects_care=True,
        draft_id=draft.pk,
        amendment_revision_id=revision.pk,
    )
    refused(signer, pair, **data)
    with transaction.atomic():
        allowed = raw(signer, pair, **data, reuse_draft=True)
    assert allowed.amendment_revision == revision


def test_exact_event_from_a_different_savepoint_cannot_be_reused(signer, pair):
    from unittest.mock import patch

    create = AuditEvent.objects.create

    def earlier_event(**values):
        with transaction.atomic():
            return create(**values)

    with patch.object(AuditEvent.objects, "create", side_effect=earlier_event):
        refused(signer, pair, rule=AUDIT)
    assert not CorrelationReview.objects.exists()
