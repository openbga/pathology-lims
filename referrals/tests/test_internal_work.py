"""Outstanding items restrict only operations that need them, even on a stale form."""

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext

from cases.tests import issued
from custody import evidence
from custody import material as custody_material
from custody import selectors as custody
from custody.models import Action, CustodyEvent
from custody.services import handover
from custody.tests.helpers import location, move, moves, scope
from further_work import links
from further_work import selectors as work
from further_work import services as orders
from further_work.models import Kind
from further_work.status import outstanding
from further_work.tests.test_domain import action, placement
from histology.checking import record_checked
from histology.microtomy import Cut, cut_slides
from histology.models import Slide
from histology.selectors import case_blocks, case_slides
from histology.services import withdraw_block
from histology.tests.test_staining_services import check, done, recut, reject, stain
from histology.usage import blocks_in_use
from processing.tests import helpers as processing
from referrals import dispatch, guards, returns
from reports.models import ReportVersion
from reports.tests.conftest import sign
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from stain_runs.tests import helpers as staining
from stain_runs.tests.conftest import *  # noqa: F403
from stations import services as stations
from stations.selectors import lookup_token, workspace
from stations.tests.helpers import scan, scan_args, start, target

from .test_dispatch import decision, immediate, scanning, sending
from .test_dispatch import inside as inside
from .test_dispatch import outside as outside

pytestmark = pytest.mark.django_db


def withdrawal(actor, case, block):
    return dict(
        actor=actor,
        case_id=case.pk,
        block_id=block.pk,
        expected_revision=block.revision,
        reason="Synthetic duplicate.",
    )


def current_handover(user, case, item, place, *, correction):
    """Issue evidence directly to exercise the service even when the page offers no action."""
    fields = moves(
        user, case, item, place, correction=correction, reason="Wrong place." if correction else ""
    )
    record = custody_material.one_item(
        custody_material.case_key(user, case.pk), fields["kind"], item.pk
    )
    head = evidence.heads(case.pk).get(kind=fields["kind"], item_id=item.pk)
    fields["token"] = evidence.issue(user, record, head, evidence.offered(), correction=correction)
    return fields


@pytest.mark.parametrize("void", [False, True])
def test_only_dedicated_resolution_and_later_handovers(
    supervisor, case, material, outside, inside, void
):
    """A return or void is permanent. A later separate movement still allows correction."""
    user, item = supervisor, material.slide
    other = location(user)
    first = moves(user, case, item, inside.location)
    saved = handover(**first)
    stale = moves(user, case, item, other)
    request = dispatch.send(**sending(user, case, outside, item))
    page = custody.history(user, **scope(case, item))
    assert page.row.status == guards.OUT and not page.row.can_move
    assert not page.token and not page.correction_token
    assert handover(**first) == saved
    with pytest.raises(ValidationError):
        handover(**stale)
    for correction in (False, True):
        with pytest.raises(ValidationError, match="return"):
            handover(**current_handover(user, case, item, other, correction=correction))
    assert CustodyEvent.objects.count() == 2

    if void:
        dispatch.void(**decision(user, request, "void"))
    else:
        returns.scan(**scanning(user, request, inside))
    page = custody.history(user, **scope(case, item))
    assert page.row.can_move and page.token and not page.correction_token
    with pytest.raises(ValidationError, match="cannot be corrected"):
        handover(**current_handover(user, case, item, other, correction=True))
    assert move(user, case, item, other).action == Action.MOVED
    assert (
        move(user, case, item, inside.location, correction=True, reason="Wrong place.").action
        == Action.CORRECTED
    )
    # A manual transfer to the very same outside location has no referral restrictions.
    move(user, case, item, outside.location_revision.location)
    assert move(user, case, item, inside.location).action == Action.RETURNED
    assert custody.history(user, **scope(case, item)).correction_token
    immediate()


def test_only_return_releases_case_and_affected_part(
    supervisor, case, parts, material, outside, inside, reason
):
    user = supervisor
    request = dispatch.send(**sending(user, case, outside, material.block, material.slide))
    dispatch.cancel(**decision(user, request, "cancel"))
    returns.scan(**scanning(user, request, inside))
    with pytest.raises(ValidationError, match="return"):
        issued.cancel_case(actor=user, case_id=case.pk, reason="Duplicate case.")
    other = raised(user, case, reason, parts[1])
    decided(user, other, "reject")
    issue = raised(user, case, reason, parts[0])
    with pytest.raises(ValidationError, match="return"):
        decided(user, issue, "reject", reviewed_material=True, cancel=True)
    case.refresh_from_db()
    assert not case.cancelled_at and not hasattr(parts[0], "rejection")
    returns.scan(**scanning(user, request, inside, position=1))
    decided(user, issue, "reject", reviewed_material=True, cancel=True)
    case.refresh_from_db()
    assert case.cancelled_at
    immediate()


def test_cut_only_selected_blocks_and_withdraw_after_return(
    supervisor, case, material, outside, inside, he
):
    block, other = material.uncut, material.block
    args = withdrawal(supervisor, case, block)
    batch = dict(actor=supervisor, case_id=case.pk, kind="initial", stain=he.pk)
    request = dispatch.send(**sending(supervisor, case, outside, block))
    assert block.pk in blocks_in_use([block.pk])
    assert [row.out for row in case_blocks(supervisor, case.pk)] == [False, True]
    with pytest.raises(ValidationError, match="return"):
        withdraw_block(**args)
    with pytest.raises(ValidationError, match="return"):
        cut_slides(**batch, cuts=[Cut(other.pk, 3, 1), Cut(block.pk, 1, 1)])
    assert Slide.objects.filter(block=other).count() == 2
    (made,) = cut_slides(**batch, cuts=[Cut(other.pk, 3, 1), Cut(block.pk, 1, 0)])
    assert made.block_id == other.pk
    returns.scan(**scanning(supervisor, request, inside))
    assert block.pk not in blocks_in_use([block.pk])
    withdraw_block(**args)
    immediate()


def test_staining_checking_and_rejection_recheck_only_required_items(
    case, material, supervisor, outside, inside
):
    user, slide, direct = supervisor, material.slide, material.direct
    request = dispatch.send(**sending(user, case, outside, direct))
    with pytest.raises(ValidationError, match="return"):
        stain(user, case, slide, direct)
    with pytest.raises(ValidationError, match="return"):
        reject(user, case, direct, to_cut_again=False)
    assert not Slide.objects.filter(stained_at__isnull=False).exists()
    returns.scan(**scanning(user, request, inside))

    parent = dispatch.send(**sending(user, case, outside, material.block))
    stain(user, case, slide, direct)
    rows = {row.pk: row for row in case_slides(user, case.pk)}
    assert rows[slide.pk].block_out and rows[slide.pk].to_check and not rows[slide.pk].can_check
    assert rows[direct.pk].can_check
    with pytest.raises(ValidationError, match="return"):
        check(user, case, direct, slide)
    assert not Slide.objects.filter(checked_at__isnull=False).exists()
    check(user, case, direct)
    returns.scan(**scanning(user, parent, inside))
    request = dispatch.send(**sending(user, case, outside, slide))
    row = next(row for row in case_slides(user, case.pk) if row.pk == slide.pk)
    assert row.out and row.to_check and not row.can_check
    with pytest.raises(ValidationError, match="return"):
        record_checked(actor=user, case_id=case.pk, slides=[slide.pk], by_scan=True)
    returns.scan(**scanning(user, request, inside))
    check(user, case, slide)
    immediate()


def test_recut_needs_an_available_parent(case, material, supervisor, outside, inside):
    request = dispatch.send(**sending(supervisor, case, outside, material.block))
    reject(supervisor, case, material.slide)
    with pytest.raises(ValidationError, match="return"):
        recut(supervisor, case, material.slide)
    returns.scan(**scanning(supervisor, request, inside))
    assert recut(supervisor, case, material.slide).replaces_id == material.slide.pk


def test_station_matches_are_not_lookup_or_observation(case, material, supervisor, outside, inside):
    user, item = supervisor, material.block
    identifier = f"{case.number}-A1"
    selected = target(case, "embedding", item)
    saved, plain, placing = (scan_args(user, selected, identifier) for _ in range(3))
    first = stations.verify(**saved)
    assert first.outcome == "matched"
    dispatch.send(**sending(user, case, outside, item))
    page = workspace(user, **selected)
    assert page.out == (page.source,) and not page.token
    retry = stations.verify(**saved)
    assert retry.scan_id == first.scan_id and retry.outcome == "stale"
    assert stations.verify(**plain).outcome == "stale"
    result = stations.verify(**placing, location_id=inside.location_id)
    assert result.outcome == "stale" and result.verified_at is None
    wrong = scan(user, target(case, "embedding", material.uncut), identifier)
    assert wrong.outcome == "mismatch"
    found = stations.lookup(actor=user, token=lookup_token(user), identifier=identifier)
    assert found.outcome == "found" and found.item == page.source
    assert CustodyEvent.objects.filter(action=Action.OBSERVED).count() == 4
    assert evidence.heads(case.pk).get().action == Action.SENT
    immediate()


def test_paired_checks_and_whole_inventory(case, material, supervisor, outside, inside):
    user = supervisor
    pair = target(case, "microtomy", material.block)
    confirmed = scan(user, pair, f"{case.number}-A1").confirmed
    pending = scan_args(user, pair, f"{case.number}-A1-1", confirmed)
    assembly = target(case, "assembly")
    start(user, case)
    assert scan(user, assembly, f"{case.number}-A1-1").outcome == "matched"
    original = workspace(user, **assembly)
    assert original.assembly.scanned == 1
    count = scan_args(user, assembly, f"{case.number}-A-1")
    placement_before_send = scan_args(user, pair, f"{case.number}-A1-1", confirmed)
    request = dispatch.send(**sending(user, case, outside, material.slide))
    assert stations.verify(**pending).outcome == "stale"
    assert scan(user, pair, f"{case.number}-A1-2", confirmed).outcome == "matched"
    page = workspace(user, **assembly)
    assert page.expected == original.expected and [item.pk for item in page.out] == [
        material.slide.pk
    ]
    assert page.assembly.changed and not page.token and not page.assembly.start_token
    assert page.assembly.scanned == 0
    with pytest.raises(ValidationError, match="inventory changed"):
        stations.start_inventory(actor=user, case_id=case.pk, token=original.assembly.start_token)
    assert stations.verify(**count).outcome == "stale"
    returns.scan(**scanning(user, request, inside))
    # The inventory itself did not change. Restore its original matches and attribution,
    # but refuse any location choice made before handling changed.
    resumed = workspace(user, **assembly)
    assert not resumed.assembly.changed and resumed.assembly.scanned == 1
    assert resumed.assembly.inventory_id == original.assembly.inventory_id
    assert resumed.assembly.rows == original.assembly.rows
    assert scan(user, assembly, f"{case.number}-A1-1").outcome == "already"
    assert (
        stations.verify(**placement_before_send, location_id=inside.location_id).outcome == "stale"
    )
    pending = scan_args(user, pair, f"{case.number}-A1-1", confirmed)
    request = dispatch.send(**sending(user, case, outside, material.block))
    assert stations.verify(**pending).outcome == "stale"
    assert not workspace(user, **pair, confirmed=confirmed).confirmed
    returns.scan(**scanning(user, request, inside))
    assert workspace(user, **pair, confirmed=confirmed).confirmed == confirmed
    assert scan(user, pair, f"{case.number}-A1-1", confirmed).outcome == "matched"
    immediate()


def test_uncounted_roster_never_allows_a_match_or_embedding_while_out(
    case, material, roster, supervisor, outside, inside
):
    user = supervisor
    slide, direct, _ = roster
    block, other = material.block, material.uncut
    embedding = processing.embed_args(user, case, block)
    for run, item, sibling in [(processing, block, other), (staining, slide, direct)]:
        planned = run.start_args(user, item, sibling)
        stale = run.start_args(user, item)
        pk = run.services.start(**planned)
        match = run.scan_args(user, pk, 0 if run is processing else item)
        dispatch.send(**sending(user, case, outside, item))
        assert run.services.start(**planned) == pk
        with pytest.raises(ValidationError):
            run.services.start(**stale)
        assert not run.selectors.available(user).filter(pk=item.pk).exists()
        page = run.selectors.workspace(user, run_id=pk)
        row = next(row for row in page.rows if row.item.pk == item.pk)
        assert row.status == guards.OUT and not row.token
        assert run.services.scan(**match, location_id=inside.location_id).outcome == "stale"
        assert run.scan(user, pk, 1 if run is processing else sibling).outcome == "matched"
        if run is processing:
            assert not row.embed_token
            with pytest.raises(ValidationError):
                run.services.embed(**embedding)
            run.services.end(**run.end_args(user, pk))
        else:
            assert not row.control.can_start
            run.close(user, pk)
        assert run.selectors.workspace(user, run_id=pk).missing == 1
    immediate()


def test_availability_read_cost_does_not_grow_per_item(case, material, supervisor, outside):
    def reading():
        with CaptureQueriesContext(connection) as queries:
            rows = custody.case_panel(supervisor, case)
            case_blocks(supervisor, case.pk)
            case_slides(supervisor, case.pk)
        return len(queries), sum(row.status == guards.OUT for row in rows)

    dispatch.send(**sending(supervisor, case, outside, material.direct))
    baseline, count = reading()
    assert count == 1
    dispatch.send(
        **sending(supervisor, case, outside, material.uncut, material.slide, material.aside)
    )
    assert reading() == (baseline, 4)


def test_order_source_rechecked_without_losing_existing_retry(
    slide_case, signer, supervisor, outside
):
    case, slide = slide_case
    submitted = placement(case, slide, signer)
    saved = orders.place(**submitted)
    orders.cancel(**action(signer, saved, "cancel"), reason="Example correction.")
    prior = placement(case, slide, signer)
    dispatch.send(**sending(supervisor, case, outside, slide.block))
    assert {s.key for s in work.options(signer, case.pk).sources} == {f"slide:{slide.pk}"}
    with pytest.raises(ValidationError):
        orders.place(**prior)
    assert orders.place(**submitted) == saved


def test_slide_order_can_wait_for_parent_or_be_cancelled(
    slide_case, signer, histotechnologist, supervisor, outside, inside
):
    case, slide = slide_case
    saved = orders.place(**placement(case, slide, signer, source=f"slide:{slide.pk}"))
    before = action(histotechnologist, saved, "produce")
    request = dispatch.send(**sending(supervisor, case, outside, slide.block))
    page = work.detail(histotechnologist, case.pk, saved.pk)
    assert "return" in page.blocked and "produce" not in page.tokens
    assert "cancel" in work.detail(signer, case.pk, saved.pk).tokens
    with pytest.raises(ValidationError):
        orders.produce(**before)
    assert outstanding().get() == saved
    returns.scan(**scanning(supervisor, request, inside))
    assert orders.produce(**action(histotechnologist, saved, "produce")).slide.block == slide.block
    immediate()


def test_reopening_completed_output_requires_available_source(
    slide_case, signer, histotechnologist, supervisor, outside, inside
):
    case, slide = slide_case
    order = orders.place(**placement(case, slide, signer))
    output = orders.produce(**action(histotechnologist, order, "produce")).slide
    done(histotechnologist, case, output)
    request = dispatch.send(**sending(supervisor, case, outside, slide.block))
    with pytest.raises(ValidationError, match="return"):
        reject(histotechnologist, case, output)
    output.refresh_from_db()
    assert not output.is_rejected and not outstanding().exists()
    returns.scan(**scanning(supervisor, request, inside))
    reject(histotechnologist, case, output)
    assert outstanding().get() == order
    immediate()


@pytest.mark.usefixtures("renderer")
def test_signed_completion_remains_readable_but_cannot_reopen_while_out(
    slide_case, signer, histotechnologist, supervisor, outside, inside
):
    case, slide = slide_case
    sign(signer, case)
    proposal = placement(
        case,
        slide,
        signer,
        target_id=ReportVersion.objects.get().pk,
        kind=Kind.UNSTAINED,
        revision_id=None,
    )
    order = orders.place(**proposal)
    orders.produce(**action(histotechnologist, order, "produce"))
    prior = action(signer, order, "invalidate")
    request = dispatch.send(**sending(supervisor, case, outside, slide.block))
    page = work.detail(signer, case.pk, order.pk)
    assert "return" in page.blocked and "invalidate" not in page.tokens
    assert links.for_addendum(signer, case.pk, page.completion_id)
    with pytest.raises(ValidationError):
        orders.invalidate(**prior, reason="Example reason.")
    returns.scan(**scanning(supervisor, request, inside))
    orders.invalidate(**action(signer, order, "invalidate"), reason="Example reason.")
    assert outstanding().get() == order
    immediate()
