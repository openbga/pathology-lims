"""Run evidence and new checks are protected even outside the ordinary service paths."""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from core.models import AuditEvent
from custody import events
from custody.models import CustodyEvent
from histology.checking import record_checked, record_stained
from histology.models import Slide
from stain_runs import evidence, selectors, services
from stain_runs.models import Attempt, Expected, Member, Result, Run
from stain_runs.tests.helpers import close, scan, scan_args, start
from stations.identifiers import resolve
from stations.models import Kind, Scan, Station
from stations.services import record_run_scan
from stations.submissions import Selection
from stations.tests.helpers import scan as station_scan
from stations.tests.helpers import target

pytestmark = pytest.mark.django_db


def _immediate():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_all_history_is_immutable(roster, supervisor):
    slide = roster[0]
    pk = start(supervisor, slide)
    scan(supervisor, pk, slide)
    close(supervisor, pk)
    _immediate()
    for model in (Run, Expected, Attempt, Member, Result):
        assert model.objects.count() == 1
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"UPDATE {model._meta.db_table} SET id = id")
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM {model._meta.db_table}")


def test_exact_revision_checksum_ancestry_and_complete_roster(roster, supervisor, material):
    slide, direct, other = roster
    pk = start(supervisor, slide)
    saved = Run.objects.values().get(pk=pk)
    for name in ("id", "started_at", "submission_id"):
        del saved[name]
    expected = Expected.objects.values().get(run_id=pk)
    del expected["id"]
    past = timezone.now() - timedelta(days=1)
    for change in [
        {"stainer": " "},
        {"expected_count": 0},
        {"started_at": past},
        {"fluorescent": None},
        {"stain_revision_id": material.slide.stain_revision_id},
        {"checksum": "0" * 64},
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            Run.objects.create(**(saved | change), submission_id=uuid4())
    with pytest.raises(IntegrityError), transaction.atomic():
        Run.objects.create(**saved, submission_id=uuid4())
        _immediate()
    with pytest.raises(IntegrityError), transaction.atomic():
        Expected.objects.create(**(expected | {"slide_id": other.pk}))
    for change in [
        {"case_id": other.part.case_id},
        {"slide_id": material.slide.pk},
        {"part_id": other.part_id},
        {"block_id": None},
        {"block_revision": None},
        {"case_revision": 5},
        {"part_revision": 5},
        {"block_revision": 5},
        {"slide_revision": 5},
        {"slide_id": direct.pk},
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            run = Run.objects.create(**saved, submission_id=uuid4())
            Expected.objects.create(**(expected | change | {"run_id": run.pk}))
    assert Run.objects.count() == Expected.objects.count() == 1


def _raw_attempt(user, fields):
    run_id, expected_id = fields["run_id"], fields["expected_id"]
    claim = evidence.read(user, fields["token"], "scan", run_id, expected_id)
    selected = Expected.objects.get(pk=expected_id)
    target = Selection(Station.STAINING, selected.case_id, Kind.SLIDE, selected.slide_id)
    result, created = record_run_scan(
        actor=user,
        target=target,
        submission=evidence.station(claim, run_id, expected_id),
        item=resolve(user, fields["identifier"]),
        stale=False,
    )
    assert created and result.outcome == "matched"
    return dict(expected_id=expected_id, scan_id=result.scan_id, review_digest=claim.material)


def test_generic_observations_reassigned_matches_and_concurrent_open_memberships_are_refused(
    roster, case, supervisor
):
    slide, direct, _ = roster
    pk = start(supervisor, slide, direct)
    second = start(supervisor, slide)
    fields = scan_args(supervisor, pk, slide)
    other = scan_args(supervisor, second, slide)
    generic = station_scan(supervisor, target(case, "staining", slide), fields["identifier"])
    with pytest.raises(IntegrityError), transaction.atomic():
        Attempt.objects.create(
            expected_id=fields["expected_id"],
            scan_id=generic.scan_id,
            review_digest="0" * 64,
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        entry = _raw_attempt(supervisor, fields)
        Attempt.objects.create(**(entry | {"expected_id": other["expected_id"]}))
    with pytest.raises(IntegrityError), transaction.atomic():
        Attempt.objects.create(**_raw_attempt(supervisor, fields))
        _immediate()
    with pytest.raises(IntegrityError), transaction.atomic():
        attempt = Attempt.objects.create(**_raw_attempt(supervisor, fields))
        Member.objects.create(expected=attempt.expected, attempt=attempt, slide=direct)
    first = services.scan(**fields)
    assert first.outcome == "matched"
    with pytest.raises(IntegrityError), transaction.atomic():
        competing = Attempt.objects.create(**_raw_attempt(supervisor, other))
        Member.objects.create(expected=competing.expected, attempt=competing, slide=slide)
    repeat = scan(supervisor, pk, slide)
    with pytest.raises(IntegrityError), transaction.atomic():
        Member.objects.create(
            expected_id=fields["expected_id"],
            slide=slide,
            attempt=Attempt.objects.get(scan_id=repeat.scan_id),
        )
    assert Member.objects.get().attempt.scan_id == first.scan_id
    assert Scan.objects.count() == CustodyEvent.objects.count() == 3


def test_terminal_result_requires_members_staining_complete_statuses_and_a_single_ending(
    roster, supervisor, case
):
    slide = roster[0]
    pk = start(supervisor, slide)
    base = dict(
        run_id=pk,
        actor=supervisor,
        outcome="acceptable",
        reaction="acceptable",
        control_reference="ZZ",
    )

    def write(**changes):
        Result.objects.create(**(base | changes), submission_id=uuid4())

    with pytest.raises(IntegrityError), transaction.atomic():
        write()
    scan(supervisor, pk, slide)
    with pytest.raises(IntegrityError), transaction.atomic():
        write()
    record_stained(actor=supervisor, case_id=case.pk, slides=[slide])
    for change in [
        {"reaction": "unacceptable"},
        {"reaction": "missing"},
        {"reaction": "unknown"},
        {"positive": "acceptable"},
        {"negative": "missing"},
        {"control_reference": "   "},
        {"control_reference": ""},
        {"outcome": "not_required"},
        {"reason": "Not an abandonment"},
        {"ended_at": timezone.now() - timedelta(days=1)},
        {"outcome": "abandoned", "reason": "Example.", "reaction": "", "control_reference": ""},
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            write(**change)
    close(supervisor, pk)
    with pytest.raises(IntegrityError), transaction.atomic():
        write()
    with pytest.raises(IntegrityError), transaction.atomic():
        Attempt.objects.create(
            expected=Expected.objects.get(),
            scan_id=Scan.objects.get().pk,
            review_digest="0" * 64,
        )
    assert Result.objects.count() == 1


def test_database_checks_ordinary_staining_latest_result_and_open_membership(
    roster, supervisor, case, pas, material
):
    from histology.microtomy import Cut, cut_slides

    slide = roster[0]
    (plain,) = cut_slides(
        actor=supervisor,
        case_id=case.pk,
        cuts=[Cut(material.uncut.pk, 1, 1)],
        kind="initial",
        stain=pas.pk,
    )
    record_stained(actor=supervisor, case_id=case.pk, slides=[plain, slide])

    def refused(item):
        with pytest.raises(IntegrityError, match="required control"), transaction.atomic():
            Slide.objects.filter(pk=item.pk).update(
                checked_at=timezone.now(), checked_by=supervisor
            )

    refused(slide)
    pk = start(supervisor, plain)
    scan(supervisor, pk, plain)
    refused(plain)
    services.end(
        actor=supervisor, run_id=pk, token=selectors.workspace(supervisor, run_id=pk).end_token
    )
    for status in ("missing", "acceptable", "unacceptable", "acceptable"):
        pk = start(supervisor, slide)
        scan(supervisor, pk, slide)
        refused(slide)
        close(supervisor, pk, status)
        if status != "acceptable":
            refused(slide)
    record_checked(actor=supervisor, case_id=case.pk, slides=[slide, plain])


def test_backward_clock_keeps_previous_attempt_and_rolls_back_the_later_observation(
    roster, supervisor, monkeypatch
):
    slide, direct, _ = roster
    pk = start(supervisor, slide, direct)
    with connection.cursor() as cursor:
        cursor.execute("SELECT statement_timestamp()")
        earlier = cursor.fetchone()[0]
    scan(supervisor, pk, slide)
    pending = scan_args(supervisor, pk, direct)
    original = events.position

    def behind(*args, **kwargs):
        return replace(original(*args, **kwargs), occurred_at=earlier)

    with monkeypatch.context() as patch:
        patch.setattr(events, "position", behind)
        with pytest.raises(ValidationError, match="server clock") as error:
            services.scan(**pending)
        assert error.value.code == "time_order"
    assert Scan.objects.count() == Attempt.objects.count() == Member.objects.count() == 1
    assert (
        CustodyEvent.objects.count()
        == AuditEvent.objects.filter(action=services.ATTEMPTED).count()
        == 1
    )
    assert services.scan(**pending).outcome == "matched"


@pytest.mark.django_db(transaction=True)
def test_staged_upgrade_keeps_prior_checked_slides_and_refuses_reversal_after_use(
    roster, case, another_case, supervisor
):
    """Old checked slides stay checked, without inferring any historical acceptance."""
    slide, direct, other = roster
    record_stained(actor=supervisor, case_id=case.pk, slides=[slide, direct])
    record_stained(actor=supervisor, case_id=another_case.pk, slides=[other])
    executor = MigrationExecutor(connection)
    original = executor.loader.graph.leaf_nodes()
    checked = timezone.now()
    try:
        old = executor.migrate([("stain_runs", None)])
        old.apps.get_model("histology", "Slide").objects.filter(pk=slide.pk).update(
            checked_at=checked, checked_by_id=supervisor.pk
        )
        staged = MigrationExecutor(connection).migrate([("stain_runs", "0001_initial")])
        staged.apps.get_model("histology", "Slide").objects.filter(pk=direct.pk).update(
            checked_at=checked, checked_by_id=supervisor.pk
        )
    finally:
        MigrationExecutor(connection).migrate(original)
    assert Slide.objects.filter(checked_at=checked, checked_by=supervisor).count() == 2
    assert not Member.objects.exists() and not Result.objects.exists()
    assert not selectors.available(supervisor).filter(pk__in=[slide.pk, direct.pk]).exists()
    with pytest.raises(ValidationError, match="acceptable control"):
        record_checked(actor=supervisor, case_id=another_case.pk, slides=[other])
    pk = start(supervisor, other)
    scan(supervisor, pk, other)
    close(supervisor, pk)
    try:
        with pytest.raises(DatabaseError, match="history must be retained"):
            MigrationExecutor(connection).migrate([("stain_runs", None)])
    finally:
        MigrationExecutor(connection).migrate(original)
    assert set(original) <= set(MigrationExecutor(connection).loader.applied_migrations)
    assert selectors.workspace(supervisor, run_id=pk).counted == 1
    record_checked(actor=supervisor, case_id=another_case.pk, slides=[other])
