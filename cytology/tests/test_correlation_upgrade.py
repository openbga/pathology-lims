"""Adding the review ledger does not rewrite earlier signed versions or assign grants."""

import pytest
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor

from core.models import AuditEvent
from cytology.models import CorrelationReview
from histology.tests.conftest import he as he
from reports.models import GynecologyRelease, ReportFile, ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.test_review_round1_storage import archive, migrate, restore_release

from .correlation_helpers import correlation_cases as correlation_cases

pytestmark = pytest.mark.django_db(transaction=True)

PRIOR = ("cytology", "0008_rescreen")
CURRENT = ("cytology", "0009_correlation")


def test_add_review_storage_to_populated_ledger(signer, correlation_cases):
    with restore_release():
        migrate(PRIOR)
        assert CorrelationReview._meta.db_table not in connection.introspection.table_names()
        peer = correlation_cases.negative()
        opinion = correlation_cases.flagged()
        surgery = correlation_cases.surgery()
        original = archive(GynecologyRelease, ReportVersion, ReportFile, AuditEvent)
    assert archive(*original) == original
    assert not CorrelationReview.objects.exists()
    with connection.cursor() as cursor:
        cursor.execute("SELECT trigger_id, peer_id FROM cytology_correlation_pairs")
        assert set(cursor.fetchall()) == {(opinion.pk, surgery.pk), (opinion.pk, peer.pk)}


def test_reversal_preserves_an_unlinked_audit(signer):
    event = AuditEvent.objects.create(
        actor=signer,
        action="cytology.correlationreview",
        object_type="cytology.correlationreview",
        object_id="1",
    )
    with restore_release():
        with pytest.raises(DatabaseError, match="Refusing to unapply cytology.0009"):
            migrate(PRIOR)
        assert CURRENT in MigrationExecutor(connection).loader.applied_migrations
        assert AuditEvent.objects.get(pk=event.pk) == event
