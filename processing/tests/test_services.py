"""Independent expected lists, identity checks, physical membership and embedding."""

import json
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.views.debug import SafeExceptionReporterFilter

from cases.models import Case
from cases.tests import issued
from cases.tests.test_corrections import details_of
from core.models import AuditEvent
from custody.models import CustodyEvent
from custody.tests.helpers import edit, location, move
from histology.checking import histology_work
from histology.services import add_blocks, withdraw_block
from processing import selectors, services
from processing.models import Attempt, Embedding, End, Expected, Member, Run
from processing.tests.helpers import embed_args, end_args, scan, scan_args, start, start_args
from reports.tests.conftest import seen_by, sign
from stations.models import Scan
from stations.services import verify
from stations.tests.helpers import scan as station_scan
from stations.tests.helpers import target

pytestmark = pytest.mark.django_db


def test_roster_and_first_count_preserve_attribution_and_missing(
    case, material, histotechnologist, supervisor, billing
):
    user = histotechnologist
    before = histology_work(case.pk)
    fields = start_args(user, material.uncut, material.block)
    pk = services.start(**fields)
    assert services.start(**fields) == pk
    assert not Scan.objects.exists() and histology_work(case.pk) == before
    page = selectors.workspace(user, run_id=pk)
    assert page.missing == page.expected == 2 and not page.counted
    assert [row.item.identifier for row in page.rows] == [f"{case.number}-A1", f"{case.number}-A2"]
    assert page.operator == user.username and page.next_id == page.rows[0].expected_id
    assert (page.processor, page.program) == (fields["processor"], fields["program"])
    args = scan_args(user, pk)
    first = services.scan(**args)
    assert first.outcome == "matched" and not first.already
    assert services.scan(**args) == first and Scan.objects.count() == 1
    repeat = scan(supervisor, pk)
    assert repeat.already and repeat.outcome == "matched" and repeat.scan_id != first.scan_id
    assert histology_work(case.pk) == before + 1
    assert Scan.objects.count() == CustodyEvent.objects.filter(action="verified").count() == 2
    assert Member.objects.get().attempt.scan_id == first.scan_id
    assert services.start(**fields) == pk
    end = end_args(supervisor, pk)
    assert services.end(**end) == services.end(**end) == pk
    final = selectors.workspace(user, run_id=pk)
    row, missing = final.rows
    assert final.counted == final.missing == 1 and not final.repeated
    assert row.scanned_by == user.username and row.repeats == 1 and not missing.scan_id
    assert final.started_at <= row.scanned_at <= final.ended_at
    assert final.ended_by == supervisor.username
    assert not (final.next_id or final.end_token or row.token or missing.token)
    assert [entry.already for entry in final.attempts] == [True, False]
    assert not final.locations and histology_work(case.pk) == before + 1
    assert services.scan(**args) == first
    assert len(selectors.case_blocks(billing, case.pk)[row.item.pk].other_runs) == 1
    summary = selectors.runs(user).get()
    assert (summary["counted"], summary["expected"], summary["missing"]) == (1, 2, 1)
    assert summary["operator"] == user.username and summary["ended_at"] == final.ended_at
    assert not Embedding.objects.exists() and not summary["is_demonstration"]
    assert AuditEvent.objects.filter(action=services.COUNTED).get().after == {
        "case": case.pk,
        "run": pk,
        "expected": row.expected_id,
        "block": row.item.pk,
        "scan": first.scan_id,
    }
    assert AuditEvent.objects.filter(action=services.STARTED).get().after == {"expected": 2}


def test_each_run_needs_its_own_match_and_review(case, material, supervisor):
    first = start(supervisor, material.block)
    pending = start(supervisor, material.block)
    stale = start_args(supervisor, material.block)
    assert not selectors.workspace(supervisor, run_id=first).rows[0].other_runs
    scan(supervisor, first)
    with pytest.raises(ValidationError, match="changed"):
        services.start(**stale)
    second = selectors.workspace(supervisor, run_id=pending)
    assert second.missing == 1 and not second.repeated
    (prior,) = second.rows[0].other_runs
    assert prior.run_id == first and not prior.ended_at
    scan(supervisor, pending)
    review = selectors.workspace(supervisor, run_id=pending)
    assert review.repeated == 1 and not review.missing
    assert selectors.workspace(supervisor, run_id=first).repeated == 1
    ending = end_args(supervisor, first)
    services.end(**end_args(supervisor, pending))
    with pytest.raises(ValidationError, match="changed"):
        services.end(**ending)
    (prior,) = selectors.workspace(supervisor, run_id=first).rows[0].other_runs
    assert prior.run_id == pending and prior.ended_at
    services.end(**end_args(supervisor, first))
    assert Member.objects.count() == Run.objects.count() == End.objects.count() == 2
    assert len(selectors.case_blocks(supervisor, case.pk)[material.block.pk].other_runs) == 2


def test_mismatch_and_unknown_keep_only_resolved_keys(
    case, another_case, material, supervisor, caplog, settings, monkeypatch
):
    pk = start(supervisor, material.block, material.uncut)
    wrong = scan_args(supervisor, pk) | {"identifier": another_case.number}
    result = services.scan(**wrong)
    assert result.outcome == "mismatch" and result.item.case_id == another_case.pk
    assert result.identifier == f"{case.number}-A1"
    assert services.scan(**wrong) == result
    with pytest.raises(ValidationError):
        services.scan(**(wrong | {"identifier": case.number}))
    private = "ZZ-unrecognized-text"
    unknown = scan_args(supervisor, pk) | {"identifier": private}
    result = services.scan(**unknown)
    assert result.outcome == "unknown" and result.item is None
    assert not Member.objects.exists()
    assert CustodyEvent.objects.filter(action="observed").count() == 2
    assert Attempt.objects.count() == Scan.objects.count() == 2
    assert selectors.workspace(supervisor, run_id=pk).missing == 2
    audit = list(
        AuditEvent.objects.filter(
            action__in=(services.ATTEMPTED, "stations.scanned", "custody.recorded")
        ).values_list("after", flat=True)
    )
    assert len(audit) == 6 and "patient" not in json.dumps(audit)
    assert private not in json.dumps(audit) + str(list(Scan.objects.values())) + caplog.text

    def fail(**kwargs):
        raise BufferError("Synthetic failure")

    settings.DEBUG = False
    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(BufferError) as failure:
        services.scan(**(scan_args(supervisor, pk) | {"identifier": private}))
    reporter = SafeExceptionReporterFilter()
    frame = next(e.frame.raw for e in failure.traceback if e.frame.code.name == "scan")
    assert dict(reporter.get_traceback_frame_variables(None, frame))["identifier"] == (
        reporter.cleansed_substitute
    )
    assert Attempt.objects.count() == Scan.objects.count() == 2


def test_embedding_is_explicit_once_and_independent(case, material, supervisor, histotechnologist):
    first = embed_args(histotechnologist, case, material.block)
    second = embed_args(supervisor, case, material.block)
    before = histology_work(case.pk)
    station_scan(supervisor, target(case, "embedding", material.block), f"{case.number}-A1")
    assert not Embedding.objects.exists() and histology_work(case.pk) == before
    saved = services.embed(**first)
    assert not saved.already and saved.embedded_by == histotechnologist.username
    for args in [first, second]:
        repeated = services.embed(**args)
        assert repeated.already and repeated.embedded_at == saved.embedded_at
        assert repeated.embedded_by == saved.embedded_by
    assert histology_work(case.pk) == before + 1
    assert Scan.objects.count() == Embedding.objects.count() == 1 and not Run.objects.exists()
    assert AuditEvent.objects.get(action=services.EMBEDDED).after == {
        "case": case.pk,
        "block": material.block.pk,
    }
    pk = start(supervisor, material.block, material.uncut)
    scan(supervisor, pk, 1)
    services.end(**end_args(supervisor, pk))
    row, other = selectors.workspace(supervisor, run_id=pk).rows
    assert row.embedded_at == saved.embedded_at and not row.embed_token
    assert other.embed_token and not other.embedded_at
    services.embed(
        actor=supervisor,
        case_id=case.pk,
        block_id=other.item.pk,
        token=other.embed_token,
    )
    assert Embedding.objects.count() == Scan.objects.count() == 2


@pytest.mark.parametrize("role", ["pathologist", "billing", "portal", "superuser"])
def test_reader_scope_and_role_denial(role, material, case, supervisor, make_user, clinic):
    if role == "portal":
        user = make_user("other", client=clinic)
    elif role == "superuser":
        user = make_user("other", is_superuser=True, is_staff=True)
    else:
        user = make_user("other", role)
    fields = start_args(supervisor, material.block)
    pk = services.start(**fields)
    scan(supervisor, pk)
    services.embed(**embed_args(supervisor, case, material.block))
    if role in ("portal", "superuser"):
        with pytest.raises(PermissionDenied):
            selectors.case_blocks(user, case.pk)
    else:
        rows = selectors.case_blocks(user, case.pk)
        assert rows[material.block.pk].embedded_by == supervisor.username
        assert rows[material.block.pk].other_runs[0].run_id == pk
        assert not any(row.embed_token or row.token for row in rows.values())
    with pytest.raises(PermissionDenied):
        selectors.available(user)
    with pytest.raises(PermissionDenied):
        selectors.runs(user)
    with pytest.raises(PermissionDenied):
        selectors.workspace(user, run_id=pk)
    with pytest.raises(PermissionDenied):
        selectors.review(user, processor="A", program="B", block_ids=[material.block.pk])
    for operation, kwargs in [
        (services.start, fields),
        (services.scan, scan_args(supervisor, pk)),
        (services.end, end_args(supervisor, pk)),
        (services.embed, embed_args(supervisor, case, material.uncut)),
    ]:
        with pytest.raises(PermissionDenied):
            operation(**(kwargs | {"actor": user}))


def test_tampered_evidence_duplicates_and_generic_station_are_refused(
    case, material, supervisor, histotechnologist, make_user
):
    admin = make_user("director", "admin")
    user = supervisor
    fields = start_args(user, material.block)
    for change in [
        {"actor": histotechnologist},
        {"processor": " "},
        {"program": "x" * 121},
        {"block_ids": [material.block.pk, material.block.pk]},
        {"block_ids": []},
        {"block_ids": [True]},
        {"block_ids": [2**63]},
        {"block_ids": [material.uncut.pk]},
        {"token": fields["token"][:-1]},
        {"token": "a" * 513},
        {"token": None},
    ]:
        with pytest.raises(ValidationError):
            services.start(**(fields | change))
    assert not Run.objects.exists()
    pk = services.start(**fields)
    for change in [{"block_ids": [material.uncut.pk]}, {"program": "Elsewhere"}]:
        with pytest.raises(ValidationError):
            services.start(**(fields | change))
    args = scan_args(user, pk)
    for change in [
        {"expected_id": args["expected_id"] + 1},
        {"run_id": pk + 1},
        {"token": fields["token"]},
        {"expected_id": True},
        {"actor": histotechnologist},
    ]:
        with pytest.raises(ValidationError):
            services.scan(**(args | change))
    with pytest.raises(Case.DoesNotExist):
        verify(
            actor=supervisor,
            token=args["token"],
            identifier=args["identifier"],
            **target(case, "processing", material.block),
        )
    assert not Scan.objects.exists()
    scan(admin, pk)
    end = end_args(admin, pk)
    services.end(**end)
    with pytest.raises(ValidationError, match="ended"):
        services.scan(**args)
    assert not selectors.workspace(admin, run_id=pk).rows[0].token
    with pytest.raises(ValidationError):
        services.embed(
            **(embed_args(admin, case, material.block) | {"block_id": material.uncut.pk})
        )


def test_new_blocks_never_join_and_stale_review_needs_current_versions(case, material, supervisor):
    pk = start(supervisor, material.block)
    add_blocks(
        actor=supervisor,
        case_id=case.pk,
        part_id=material.part.pk,
        first_number=3,
        blocks=["Example"],
    )
    page = selectors.workspace(supervisor, run_id=pk)
    assert page.expected == 1 and page.rows[0].item.pk == material.block.pk
    candidates = selectors.available(supervisor)
    assert [b.identifier for b in candidates] == [f"{case.number}-A{i}" for i in range(1, 4)]
    new = start_args(supervisor, material.block)
    old = scan_args(supervisor, pk)
    old_embedding = embed_args(supervisor, case, material.block)
    issued.correct_case(
        actor=supervisor,
        case_id=case.pk,
        reason="Synthetic correction",
        **details_of(case, received_at=case.received_at + timedelta(minutes=1)),
    )
    with pytest.raises(ValidationError, match="changed"):
        services.start(**new)
    with pytest.raises(ValidationError, match="changed"):
        services.embed(**old_embedding)
    assert services.scan(**old).outcome == "stale"
    assert not Member.objects.exists() and CustodyEvent.objects.get().action == "observed"
    assert scan(supervisor, pk).outcome == "matched"
    assert Expected.objects.count() == Member.objects.count() == 1


@pytest.mark.parametrize("counted", [False, True])
def test_withdrawal_remains_possible_without_slides_and_retains_work(
    case, material, supervisor, counted
):
    block = material.uncut
    pk = start(supervisor, block)
    if counted:
        scan(supervisor, pk)
    old = scan_args(supervisor, pk)
    embedding = embed_args(supervisor, case, block)
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=block.pk,
        expected_revision=1,
        reason="Unused synthetic block",
    )
    assert not selectors.available(supervisor).filter(pk=block.pk).exists()
    with pytest.raises(ValidationError):
        start(supervisor, block)
    with pytest.raises(ValidationError):
        services.embed(**embedding)
    assert services.scan(**old).outcome == "stale"
    services.end(**end_args(supervisor, pk))
    page = selectors.workspace(supervisor, run_id=pk)
    (row,) = page.rows
    assert row.status == "Withdrawn" and not row.token and not row.embed_token
    assert page.counted == int(counted) and page.missing == int(not counted)


def test_case_closure_refuses_work_but_an_existing_ledger_can_end(
    case, material, supervisor, billing
):
    pk = start(supervisor, material.block)
    args = scan_args(supervisor, pk)
    embedding = embed_args(supervisor, case, material.block)
    ending = end_args(supervisor, pk)
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Synthetic duplicate.")
    with pytest.raises(ValidationError) as exc:
        services.scan(**args)
    assert exc.value.code == "closed"
    with pytest.raises(ValidationError):
        services.embed(**embedding)
    assert not Scan.objects.exists() and not Embedding.objects.exists()
    assert not selectors.available(supervisor).exists()
    assert selectors.case_blocks(billing, case.pk)[material.block.pk].status == "Cancelled"
    services.end(**ending)
    page = selectors.workspace(supervisor, run_id=pk)
    assert page.ended_at and page.missing == 1 and not page.rows[0].token


def test_sign_form_evidence_and_signed_case_with_open_run(renderer, slide_case, signer, supervisor):
    case, slide = slide_case
    pk = start(supervisor, slide.block)
    old = seen_by(signer, case)
    scan(supervisor, pk)
    with pytest.raises(ValidationError) as refusal:
        sign(signer, case, seen=old)
    assert refusal.value.code == "changed"
    old = seen_by(signer, case)
    services.embed(**embed_args(supervisor, case, slide.block))
    with pytest.raises(ValidationError) as refusal:
        sign(signer, case, seen=old)
    assert refusal.value.code == "changed"
    prior = scan_args(supervisor, pk)
    sign(signer, case)
    with pytest.raises(ValidationError) as refusal:
        services.scan(**prior)
    assert refusal.value.code == "closed"
    assert not selectors.available(supervisor).filter(pk=slide.block_id).exists()
    services.end(**end_args(supervisor, pk))
    (row,) = selectors.workspace(supervisor, run_id=pk).rows
    assert row.status == "Signed out" and row.scan_id and row.embedded_at and not row.token


def test_placement_requires_an_explicit_choice_and_current_head(case, material, supervisor):
    bench = location(supervisor)
    desk = location(supervisor, "DESK", "office")
    external = location(supervisor, "OUTSIDE", "external")
    pk = start(supervisor, material.block, material.uncut)
    page = selectors.workspace(supervisor, run_id=pk)
    assert set(page.locations) == {bench, desk}
    assert all(len(row.token) <= 512 for row in page.rows)
    first = scan_args(supervisor, pk)
    for invalid in [True, external.pk]:
        with pytest.raises(ValidationError):
            services.scan(**first, location_id=invalid)
    move(supervisor, case, material.block, bench)
    assert services.scan(**first, location_id=desk.pk).outcome == "stale"
    current = scan_args(supervisor, pk)
    saved = services.scan(**current, location_id=desk.pk)
    assert saved.verified_at.code == desk.code
    assert services.scan(**current, location_id=desk.pk) == saved
    with pytest.raises(ValidationError):
        services.scan(**current)
    repeat = scan(supervisor, pk)
    assert repeat.already and repeat.verified_at is None
    entry = CustodyEvent.objects.get(scan_id=repeat.scan_id)
    assert entry.source_id == entry.destination_id and entry.destination.location_id == desk.pk
    second = scan_args(supervisor, pk, 1)
    edit(supervisor, bench, is_active=False)
    assert services.scan(**second, location_id=bench.pk).outcome == "stale"
    assert selectors.workspace(supervisor, run_id=pk).counted == 1


def test_each_audit_failure_rolls_back_its_entire_submission(
    case, material, supervisor, monkeypatch
):
    original = services.record_event

    def fail(**kwargs):
        original(**kwargs)
        if kwargs["action"] != services.ATTEMPTED:
            raise ValidationError("Audit write failed.")

    fields = start_args(supervisor, material.block)
    with monkeypatch.context() as scope:
        scope.setattr(services, "record_event", fail)
        with pytest.raises(ValidationError, match="Audit write failed"):
            services.start(**fields)
    assert not Run.objects.exists() and not Expected.objects.exists()
    pk = services.start(**fields)
    monkeypatch.setattr(services, "record_event", fail)
    for operation, args in [
        (services.scan, scan_args(supervisor, pk)),
        (services.embed, embed_args(supervisor, case, material.block)),
        (services.end, end_args(supervisor, pk)),
    ]:
        with pytest.raises(ValidationError, match="Audit write failed"):
            operation(**args)
    for model in (Attempt, Member, Scan, CustodyEvent, Embedding, End):
        assert not model.objects.exists()
    events = AuditEvent.objects.filter(action__startswith="processing.")
    assert events.get().action == services.STARTED


def test_exact_retries_reauthorize_every_action(case, material, histotechnologist):
    user = histotechnologist
    starting = start_args(user, material.block)
    pk = services.start(**starting)
    checking = scan_args(user, pk)
    services.scan(**checking)
    embedding = embed_args(user, case, material.block)
    services.embed(**embedding)
    ending = end_args(user, pk)
    services.end(**ending)
    user.groups.clear()
    for action, args in (
        (services.start, starting),
        (services.scan, checking),
        (services.embed, embedding),
        (services.end, ending),
    ):
        with pytest.raises(PermissionDenied):
            action(**args)
    assert Attempt.objects.count() == End.objects.count() == Embedding.objects.count() == 1
