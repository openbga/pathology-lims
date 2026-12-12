"""The database applies part rejection to new records and preserves earlier checks."""

from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from custody.models import CustodyEvent
from histology.checking import record_checked
from histology.models import Slide
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from stain_runs import services
from stain_runs.models import Attempt, Expected, Result, Run
from stations.models import Scan

from .helpers import abandon_args, close, scan, scan_args, start
from .test_material_guards import before_material_guards
from .test_storage import _raw_attempt
from .test_storage_isolation import _check

pytestmark = pytest.mark.django_db


def test_database_refuses_new_roster_entries_attempts_and_completion_on_a_rejected_part(
    case, roster, supervisor, accessioner, reason
):
    slide, direct, other = roster
    earlier = start(supervisor, slide)
    scan(supervisor, earlier, slide)
    close(supervisor, earlier)
    pk = start(supervisor, slide, direct)
    scan(supervisor, pk, slide)
    waiting = scan_args(supervisor, pk, direct)
    issue = raised(accessioner, case, reason, slide.part)
    # Even an earlier match cannot be attached to this run after rejection.
    with pytest.raises(IntegrityError, match="selected stain run row"), transaction.atomic():
        matched = _raw_attempt(supervisor, waiting)
        decided(accessioner, issue, "reject", reviewed_material=True)
        Attempt.objects.create(**matched)
    decided(accessioner, issue, "reject", reviewed_material=True)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stain_runs_active_slide(%s), stain_runs_active_slide(%s), "
            "stain_runs_active_slide(%s)",
            [slide.pk, direct.pk, other.pk],
        )
        assert cursor.fetchone() == (False, False, True)
    fields = Run.objects.values(
        "stainer", "actor_id", "stain_revision_id", "checksum", "fluorescent"
    ).get(pk=pk)
    row = Expected.objects.get(pk=waiting["expected_id"])
    with pytest.raises(IntegrityError, match="reviewed slide"), transaction.atomic():
        row.pk = None
        row.run = Run.objects.create(**fields, submission_id=uuid4(), expected_count=1)
        row.save(force_insert=True)
    with pytest.raises(IntegrityError, match="rejected part"), transaction.atomic():
        Attempt.objects.create(**_raw_attempt(supervisor, waiting))
    assert Scan.objects.count() == CustodyEvent.objects.count() == 2
    # The counted slide already bears an earlier stained attribution.
    with pytest.raises(IntegrityError), transaction.atomic():
        Result.objects.create(
            run_id=pk,
            actor=supervisor,
            submission_id=uuid4(),
            outcome="acceptable",
            reaction="acceptable",
            control_reference="Example",
        )
    services.abandon(**abandon_args(supervisor, pk))
    assert Result.objects.get(run_id=pk).outcome == "abandoned"


@pytest.mark.django_db(transaction=True)
def test_existing_checks_survive_the_upgrade_and_only_fresh_checks_are_refused(
    case, roster, supervisor, accessioner, reason
):
    original = MigrationExecutor(connection).loader.graph.leaf_nodes()
    slide, direct, _ = roster
    try:
        MigrationExecutor(connection).migrate([("stain_runs", "0002_checking_gate")])
        with before_material_guards():
            pk = start(supervisor, slide, direct)
            for item in (slide, direct):
                scan(supervisor, pk, item)
            close(supervisor, pk)
            record_checked(actor=supervisor, case_id=case.pk, slides=[slide])
            checked = Slide.objects.get(pk=slide.pk).checked_at
            issue = raised(accessioner, case, reason, slide.part)
            decided(accessioner, issue, "reject", reviewed_material=True)
    finally:
        MigrationExecutor(connection).migrate(original)
    assert checked and Slide.objects.get(pk=slide.pk).checked_at == checked
    assert Result.objects.get(run_id=pk).outcome == "acceptable"
    with pytest.raises(IntegrityError, match="rejected part"), transaction.atomic():
        _check(direct, supervisor)
    assert Slide.objects.get(pk=direct.pk).checked_at is None
    # Keep all later migrations in place if the earlier guard refuses the downgrade.
    with pytest.raises(DatabaseError, match="history must be retained"), transaction.atomic():
        MigrationExecutor(connection).migrate([("stain_runs", "0002_checking_gate")])
    assert set(original) <= set(MigrationExecutor(connection).loader.applied_migrations)
