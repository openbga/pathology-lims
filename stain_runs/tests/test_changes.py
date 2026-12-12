"""Fresh evidence and role checks, observation privacy and damaged rosters."""

import json
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.views.debug import SafeExceptionReporterFilter

from cases.tests import issued
from cases.tests.test_corrections import details_of
from core.models import AuditEvent
from custody.models import CustodyEvent
from custody.tests.helpers import edit, location, move
from histology.checking import histology_work, record_checked, reject_slide
from histology.models import Slide
from stain_runs import selectors, services
from stain_runs.models import Attempt, Expected, Member, Outcome, Result, Run
from stain_runs.tests.helpers import (
    abandon_args,
    close,
    end_args,
    scan,
    scan_args,
    start,
    start_args,
)
from stations.models import Scan
from stations.services import verify
from stations.tests.helpers import scan as station_scan
from stations.tests.helpers import target

pytestmark = pytest.mark.django_db


def test_bad_selections_wrong_intent_and_different_retries_leave_no_records(
    supervisor, histotechnologist, case, material, roster
):
    slide, direct, _ = roster
    fields = start_args(supervisor, slide)
    for change in [
        {"actor": histotechnologist},
        {"stainer": " "},
        {"stainer": "x" * 121},
        {"stainer": "Other"},
        {"slide_ids": []},
        {"slide_ids": [True]},
        {"slide_ids": [2**63]},
        {"slide_ids": [direct.pk]},
        {"slide_ids": [slide.pk] * 2},
        {"slide_ids": [material.aside.pk]},
        {"token": "x" * 513},
        {"token": fields["token"][:-1]},
        {"token": None},
    ]:
        with pytest.raises(ValidationError):
            services.start(**(fields | change))
    assert not Run.objects.exists()
    pk = services.start(**fields)
    for change in [
        {"stainer": "Other"},
        {"slide_ids": [direct.pk]},
        {"fluorescent": True},
        {"fluorescent": 0},
    ]:
        with pytest.raises(ValidationError):
            services.start(**(fields | change))
    args = scan_args(supervisor, pk, slide)
    for change in [
        {"expected_id": True},
        {"expected_id": args["expected_id"] + 1},
        {"run_id": pk + 1},
        {"token": fields["token"]},
        {"actor": histotechnologist},
    ]:
        with pytest.raises(ValidationError):
            services.scan(**(args | change))
    check = target(case, "staining", slide)
    with pytest.raises(ValidationError):
        verify(actor=supervisor, token=args["token"], identifier=args["identifier"], **check)
    found = station_scan(supervisor, check, args["identifier"])
    assert found.outcome == "matched" and not Member.objects.exists()
    assert not selectors.workspace(supervisor, run_id=pk).end_token
    assert services.scan(**args).outcome == "matched"
    with pytest.raises(ValidationError):
        services.scan(**(args | {"identifier": case.number}))
    assert Scan.objects.count() == 2 and Member.objects.count() == 1


@pytest.mark.parametrize("role", ["pathologist", "billing", "portal", "superuser"])
def test_case_readers_and_run_operators_have_distinct_access(
    role, roster, supervisor, clinic, case, make_user
):
    if role == "portal":
        user = make_user("other", client=clinic)
    elif role == "superuser":
        user = make_user("other", is_superuser=True)
    else:
        user = make_user("other", role)
    fields = start_args(supervisor, roster[0])
    pk = services.start(**fields)
    empty = abandon_args(supervisor, pk)
    args = scan_args(supervisor, pk, roster[0])
    services.scan(**args)
    if role in {"portal", "superuser"}:
        with pytest.raises(PermissionDenied):
            selectors.case_controls(user, case.pk)
    else:
        assert selectors.case_controls(user, case.pk)[roster[0].pk].latest.run_id == pk
    for read in [selectors.available, selectors.runs, selectors.to_repeat]:
        with pytest.raises(PermissionDenied):
            read(user)
    with pytest.raises(PermissionDenied):
        selectors.workspace(user, run_id=pk)
    with pytest.raises(PermissionDenied):
        start_args(user, roster[0])
    for change, kwargs in [
        (services.start, fields),
        (services.scan, args),
        (services.abandon, empty),
        (services.end, end_args(supervisor, pk)),
    ]:
        with pytest.raises(PermissionDenied):
            change(**(kwargs | {"actor": user}))


def test_successful_retries_recheck_current_role(roster, make_user):
    user = make_user("director", "admin")
    fields = start_args(user, roster[0])
    pk = services.start(**fields)
    match = scan_args(user, pk, roster[0])
    services.scan(**match)
    finish = end_args(user, pk, reaction="missing")
    services.end(**finish)
    other = start(user, roster[1])
    empty = abandon_args(user, other)
    services.abandon(**empty)
    user.groups.clear()
    for change, kwargs in [
        (services.start, fields),
        (services.scan, match),
        (services.end, finish),
        (services.abandon, empty),
    ]:
        with pytest.raises(PermissionDenied):
            change(**kwargs)


def test_stale_start_scan_end_including_other_displayed_case(
    roster, case, another_case, supervisor, histotechnologist
):
    slide, direct, other = roster
    pk = start(supervisor, slide, other)
    planned = start_args(histotechnologist, slide, other)
    first = scan_args(supervisor, pk, slide)
    issued.correct_case(
        actor=supervisor,
        case_id=another_case.pk,
        reason="Corrected example.",
        **details_of(another_case, received_at=another_case.received_at + timedelta(minutes=1)),
    )
    with pytest.raises(ValidationError, match="changed"):
        services.start(**planned)
    assert services.scan(**first).outcome == "stale"
    assert not Member.objects.exists() and CustodyEvent.objects.get().action == "observed"
    assert scan(supervisor, pk, slide).outcome == "matched"
    old = end_args(supervisor, pk, reaction="missing")
    scan(histotechnologist, pk, other)
    with pytest.raises(ValidationError, match="changed"):
        services.end(**old)
    prior = end_args(supervisor, pk, reaction="missing")
    assert scan(histotechnologist, pk, other).already
    with pytest.raises(ValidationError, match="changed"):
        services.end(**prior)
    again = end_args(supervisor, pk, reaction="missing")
    issued.correct_case(
        actor=supervisor,
        case_id=case.pk,
        reason="New reference.",
        **details_of(case, submitter_reference="ZZ-EXAMPLE"),
    )
    with pytest.raises(ValidationError, match="changed"):
        services.end(**again)
    assert (
        not Result.objects.exists() and not Slide.objects.filter(stained_at__isnull=False).exists()
    )
    close(supervisor, pk, "missing")
    assert not Expected.objects.filter(slide=direct).exists()


def test_mismatches_unknown_and_submitted_references_stay_out_of_audit_and_errors(
    roster, supervisor, another_case, caplog, settings, monkeypatch
):
    slide = roster[0]
    pk = start(supervisor, slide)
    wrong = scan_args(supervisor, pk, slide) | {"identifier": another_case.number}
    seen = services.scan(**wrong)
    assert seen.outcome == "mismatch" and seen.item.case_id == another_case.pk
    assert services.scan(**wrong) == seen
    private = "ZZ-unrecognized-example"
    unknown = scan_args(supervisor, pk, slide) | {"identifier": private}
    result = services.scan(**unknown)
    assert result.outcome == "unknown" and result.item is None
    assert (
        not Member.objects.exists() and CustodyEvent.objects.filter(action="observed").count() == 2
    )
    assert not selectors.workspace(supervisor, run_id=pk).end_token
    settings.DEBUG = False
    with monkeypatch.context() as patch:

        def failed(**kwargs):
            raise BufferError("Synthetic failure")

        patch.setattr(services, "record_event", failed)
        with pytest.raises(BufferError) as failure:
            services.scan(**(scan_args(supervisor, pk, slide) | {"identifier": private}))
        reporter = SafeExceptionReporterFilter()
        frame = next(e.frame.raw for e in failure.traceback if e.frame.code.name == "scan")
        assert dict(reporter.get_traceback_frame_variables(None, frame))["identifier"] == (
            reporter.cleansed_substitute
        )
    assert Attempt.objects.count() == Scan.objects.count() == 2
    scan(supervisor, pk, slide)
    services.end(
        **end_args(supervisor, pk, reaction="acceptable", control_reference="ZZ-REFERENCE")
    )
    audit = list(
        AuditEvent.objects.filter(
            action__in=(
                services.STARTED,
                services.ATTEMPTED,
                services.COUNTED,
                services.ENDED,
                "stations.scanned",
                "custody.recorded",
            )
        ).values_list("after", flat=True)
    )
    assert len(audit) == 12
    payload = json.dumps(audit)
    assert "patient" not in payload and "ZZ-REFERENCE" not in payload
    assert private not in payload + str(list(Scan.objects.values())) + caplog.text


def test_placement_uses_offered_internal_locations_and_handling_history(case, roster, supervisor):
    slide = roster[0]
    pk = start(supervisor, slide)
    before = scan_args(supervisor, pk, slide)
    bench = location(supervisor)
    desk = location(supervisor, "DESK")
    outside = location(supervisor, "OUT", "external")
    with pytest.raises(ValidationError):
        services.scan(**before, location_id=desk.pk)
    first = scan_args(supervisor, pk, slide)
    for invalid in [True, 0, "1", outside.pk, 2**63]:
        with pytest.raises(ValidationError):
            services.scan(**first, location_id=invalid)
    move(supervisor, case, slide, bench)
    assert services.scan(**first, location_id=desk.pk).outcome == "stale"
    second = scan_args(supervisor, pk, slide)
    edit(supervisor, bench, is_active=False)
    assert services.scan(**second, location_id=bench.pk).outcome == "stale"
    current = scan_args(supervisor, pk, slide)
    saved = services.scan(**current, location_id=desk.pk)
    assert saved.outcome == "matched" and saved.verified_at.code == desk.code
    assert services.scan(**current, location_id=desk.pk) == saved
    with pytest.raises(ValidationError):
        services.scan(**current)
    assert Member.objects.count() == 1


def test_empty_or_wrong_only_runs_can_be_abandoned_but_never_completed(roster, supervisor, case):
    slide = roster[0]
    before = histology_work(case.pk)
    pk = start(supervisor, slide)
    empty = abandon_args(supervisor, pk)
    with pytest.raises(ValidationError):
        close(supervisor, pk)
    wrong = scan_args(supervisor, pk, slide) | {"identifier": case.number}
    services.scan(**wrong)
    with pytest.raises(ValidationError, match="changed"):
        services.abandon(**empty)
    fields = abandon_args(supervisor, pk)
    for bad in ["", "  ", None, "x" * 1001, "x\x00"]:
        with pytest.raises(ValidationError):
            services.abandon(**(fields | {"reason": bad}))
    assert services.abandon(**fields) == services.abandon(**fields) == pk
    with pytest.raises(ValidationError):
        services.abandon(**(fields | {"reason": "Changed"}))
    assert Result.objects.get().outcome == Outcome.ABANDONED
    assert not Member.objects.exists() and Attempt.objects.count() == 1
    assert histology_work(case.pk) == before
    assert not selectors.case_controls(supervisor, case.pk)[slide.pk].history


@pytest.mark.parametrize("inactive", ["cancelled", "rejected"])
def test_inactive_counted_slide_allows_only_run_abandonment_restoring_prior_failure(
    inactive, case, another_case, roster, supervisor
):
    slide, direct, other = roster
    earlier = start(supervisor, slide)
    scan(supervisor, earlier, slide)
    close(supervisor, earlier, "unacceptable")
    first = selectors.to_repeat(supervisor).get()
    pk = start(supervisor, *roster)
    empty = abandon_args(supervisor, pk)
    scan(supervisor, pk, slide)
    scan(supervisor, pk, other)
    another = scan_args(supervisor, pk, direct)
    old = end_args(supervisor, pk, reaction="acceptable", control_reference="ZZ")
    with pytest.raises(ValidationError):
        services.abandon(**empty)
    assert not selectors.to_repeat(supervisor).exists()
    if inactive == "cancelled":
        issued.cancel_case(actor=supervisor, case_id=another_case.pk, reason="Duplicate.")
    else:
        reject_slide(
            actor=supervisor,
            case_id=another_case.pk,
            slide_id=other.pk,
            expected_revision=other.revision,
            reason="Example.",
            to_cut_again=False,
        )
    with pytest.raises(ValidationError, match="changed"):
        services.end(**old)
    assert services.scan(**another).outcome == "stale"
    page = selectors.workspace(supervisor, run_id=pk)
    assert page.abandon_token and not page.end_token and not page.next_id
    assert all(not row.token for row in page.rows)
    assert page.counted == 2 and page.missing == 1
    fields = abandon_args(supervisor, pk)
    services.abandon(**fields)
    assert selectors.to_repeat(supervisor).get() == first
    assert not Slide.objects.get(pk=other.pk).stained_at
    assert not Slide.objects.get(pk=direct.pk).stained_at
    assert Member.objects.count() == 3
    current = selectors.case_controls(supervisor, case.pk)[slide.pk]
    assert current.latest.run_id == earlier and current.history[0].reason == fields["reason"]
    assert current.history[0].outcome == Outcome.ABANDONED
    with pytest.raises(ValidationError, match="not acceptable"):
        record_checked(actor=supervisor, case_id=case.pk, slides=[slide])


def test_unscanned_closed_case_is_retained_but_does_not_prevent_the_other_case_finishing(
    roster, another_case, supervisor
):
    slide, _, other = roster
    pk = start(supervisor, slide, other)
    scan(supervisor, pk, slide)
    previous = end_args(supervisor, pk, reaction="missing")
    late = scan_args(supervisor, pk, other)
    issued.cancel_case(actor=supervisor, case_id=another_case.pk, reason="Duplicate.")
    with pytest.raises(ValidationError):
        services.scan(**late)
    with pytest.raises(ValidationError, match="changed"):
        services.end(**previous)
    close(supervisor, pk, "missing")
    assert selectors.to_repeat(supervisor).get()["pk"] == slide.pk
    assert not Slide.objects.get(pk=other.pk).stained_at
    assert selectors.workspace(supervisor, run_id=pk).missing == 1


def test_every_write_rolls_back_with_its_audit(supervisor, roster, monkeypatch):
    slide, direct, other = roster
    fields = start_args(supervisor, slide, other)
    original = services.record_event

    def fail(action, **kwargs):
        if action == failure:
            raise ValidationError("Audit write failed.")
        return original(action=action, **kwargs)

    monkeypatch.setattr(services, "record_event", fail)
    failure = services.STARTED
    with pytest.raises(ValidationError, match="Audit write failed"):
        services.start(**fields)
    assert not Run.objects.exists() and not Expected.objects.exists()
    failure = services.COUNTED
    pk = services.start(**fields)
    empty = start(supervisor, direct)
    first = scan_args(supervisor, pk, slide)
    with pytest.raises(ValidationError, match="Audit write failed"):
        services.scan(**first)
    assert not Scan.objects.exists() and not CustodyEvent.objects.exists()
    assert not Member.objects.exists() and not Attempt.objects.exists()
    failure = services.ENDED
    services.scan(**first)
    scan(supervisor, pk, other)
    with pytest.raises(ValidationError, match="Audit write failed"):
        close(supervisor, pk)
    failure = services.ABANDONED
    with pytest.raises(ValidationError, match="Audit write failed"):
        services.abandon(**abandon_args(supervisor, empty))
    assert (
        not Result.objects.exists() and not Slide.objects.filter(stained_at__isnull=False).exists()
    )
    assert not AuditEvent.objects.filter(action="slide.stained").exists()
