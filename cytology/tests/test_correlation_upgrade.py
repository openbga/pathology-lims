"""Adding the review ledger does not rewrite earlier signed versions or assign grants."""

import pytest
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor

from clinical.tests.upgrades import before_clinical_results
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


def test_earlier_signed_cases_keep_the_kind_at_upgrade(signer, surgical, correlation_cases):
    from django.db import IntegrityError

    from catalog.models import CaseKind, CaseType
    from core.models import SignOff
    from cytology.correlation_selectors import correlation_rows

    consult = CaseType.objects.create(
        code="LOCAL", name="Local review", kind=CaseKind.SURGICAL, prefix="LC"
    )
    with restore_release():
        migrate(PRIOR)
        current = correlation_cases.flagged()
        excluded = correlation_cases.surgery()
        included = correlation_cases.surgery(legacy_consultation=consult)
        # Earlier releases allowed these edits even after issue. Neither
        # report captured a kind, so the cutover cannot infer an earlier one.
        CaseType.objects.filter(pk=surgical.pk).update(kind=CaseKind.CONSULTATION)
        CaseType.objects.filter(pk=consult.pk).update(kind=CaseKind.SURGICAL)
        original = archive(CaseType, ReportVersion, ReportFile, SignOff, AuditEvent)

    assert archive(*original) == original
    for kind in (surgical, consult):
        with pytest.raises(IntegrityError, match="signed report"):
            CaseType.objects.filter(pk=kind.pk).update(kind=kind.kind)
    row = correlation_rows(signer).get()
    assert (row.trigger_id, row.peer_id) == (current.pk, included.pk)
    assert row.peer_case_id != excluded.report.case_id
    assert archive(*original) == original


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


def test_reversal_keeps_a_recorded_review(signer, correlation_cases):
    from cytology.correlation import record_review

    from .test_correlation import form

    pair = correlation_cases.flagged(), correlation_cases.surgery()
    saved = record_review(**form(signer, pair))
    with restore_release():
        with pytest.raises(DatabaseError, match="Refusing to unapply cytology.0009"):
            migrate(PRIOR)
        assert CorrelationReview.objects.get() == saved


def test_pre_rescreen_structured_negative_remains_eligible_after_upgrade(
    signer, correlation_cases, screener, supervisor
):
    from cytology.correlation_selectors import correlation_rows
    from reports.tests.gynecology_helpers import before_remote_sites, issue_before_rescreen

    from .primary_helpers import choices, grant, screen

    case = correlation_cases.examined()
    grant(supervisor, screener)
    screen(screener, case, *choices(supervisor, suffix="OLD"))
    with restore_release():
        earlier, _ = issue_before_rescreen(screener, case)
        with before_remote_sites():
            original = archive(ReportVersion, ReportFile, AuditEvent)
    assert archive(*original) == original
    current = correlation_cases.flagged()
    row = correlation_rows(signer).get()
    assert (row.trigger_id, row.peer_id) == (current.pk, earlier.pk)


def test_pre_workflow_original_is_never_classified_by_the_case_type_alone(
    signer, correlation_cases, accession_args, accessioner, supervisor
):
    from catalog.models import CaseKind, CaseType
    from cytology.correlation_selectors import correlation_rows
    from histology.tests.helpers import accession_case
    from reports.tests.conftest import part_ids, sign
    from reports.tests.gynecology_helpers import before_intraoperative, before_remote_sites
    from signout.diagnosis import save_diagnosis
    from signout.services import take_case
    from signout.tests.conftest import gross_all

    kind = CaseType.objects.create(
        code="EARLY", name="Example earlier cytology", kind=CaseKind.GYN_CYTOLOGY, prefix="EG"
    )
    with restore_release():
        migrate(("cytology", "0003_screening"))
        earlier = accession_case(actor=accessioner, **accession_args(case_type=kind))
        # Restore the material and custody rules for today's case reader only
        # after accession, while keeping the earlier report schema.
        migrate(("reports", "0019_gynecology_gates"), ("consultations", "0004_returns"))
        with before_clinical_results():
            gross_all(supervisor, earlier)
            take_case(actor=signer, case_id=earlier.pk, seen=None)
        with before_intraoperative(earlier), before_remote_sites():
            save_diagnosis(
                actor=signer, case_id=earlier.pk, parts=part_ids(earlier), text="Example."
            )
            sign(signer, earlier)
            original = archive(ReportVersion, ReportFile)
    assert archive(*original) == original
    current = correlation_cases.flagged()
    assert correlation_rows(signer, "all").get().trigger_id == current.pk
    assert not correlation_rows(signer).exists()
