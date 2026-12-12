"""What was scanned and where it was confirmed are different facts."""

import json
from types import SimpleNamespace

import pytest
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext

from cases.tests import issued
from core.models import AuditEvent
from custody import evidence
from custody.events import RECORDED
from custody.models import CustodyEvent
from custody.selectors import history
from custody.tests.helpers import edit, location, move, scope
from histology.microtomy import Cut, cut_slides
from histology.services import withdraw_block
from stations import submissions
from stations.models import Scan
from stations.selectors import lookup_token, workspace
from stations.services import lookup, verify
from stations.tests.helpers import scan, scan_args, start, target

pytestmark = pytest.mark.django_db


def test_only_the_matched_item_moves_and_blank_preserves_location(
    case, material, supervisor, plain_assistant, histotechnologist
):
    desk = location(supervisor, "DESK", "office")
    bench = location(supervisor)
    location(supervisor, "OUT", "external")
    retired = location(supervisor, "OLD")
    edit(supervisor, retired, is_active=False)
    selected = target(case, "grossing", material.part)
    page = workspace(plain_assistant, **selected)
    assert set(page.locations) == {bench, desk}
    args = scan_args(plain_assistant, selected, material.part.label) | {"location_id": bench.pk}
    parent = verify(**args)
    assert parent.outcome == "matched" and parent.verified_at.code == bench.code
    assert parent.operator == plain_assistant.username and verify(**args) == parent
    with pytest.raises(ValidationError):
        verify(**(args | dict(location_id=desk.pk)))
    with pytest.raises(ValidationError):
        verify(**(args | dict(location_id=None)))
    assert CustodyEvent.objects.count() == 1
    assert history(supervisor, **scope(case, material.block)).row.location is None
    child = verify(
        **scan_args(plain_assistant, selected, f"{case.number}-A1", parent.confirmed),
        location_id=desk.pk,
    )
    assert child.outcome == "matched" and child.verified_at.code == desk.code
    assert history(supervisor, **scope(case, material.part)).row.location == bench
    assert history(supervisor, **scope(case, material.block)).row.location == desk
    assert history(supervisor, **scope(case, material.slide)).row.location is None
    edit(supervisor, desk, is_active=False)
    blank = scan(histotechnologist, target(case, "embedding", material.block), f"{case.number}-A1")
    assert blank.outcome == "matched" and blank.verified_at is None
    current = history(supervisor, **scope(case, material.block))
    assert not current.row.location.is_active and current.row.handler == histotechnologist.username
    assert current.events[-1].source == current.events[-1].destination
    assert current.events[-1].source.code == desk.code
    assert not current.events[-1].relinquished_by and not current.events[-1].received_by
    assert Scan.objects.count() == CustodyEvent.objects.count() == 3


@pytest.mark.parametrize("direct", [False, True])
def test_microtomy_and_staining_confirm_each_item_independently(
    case, material, supervisor, histotechnologist, direct
):
    first = location(supervisor)
    second = location(supervisor, "PROC", "processor")
    source, slide = (material.part, material.direct) if direct else (material.block, material.slide)
    selected = target(case, "microtomy", source)
    user = histotechnologist
    parent = verify(
        **scan_args(user, selected, workspace(user, **selected).source.identifier),
        location_id=first.pk,
    )
    label = f"{case.number}-{'A' if direct else 'A1'}-1"
    child = verify(**scan_args(user, selected, label, parent.confirmed), location_id=second.pk)
    assert child.verified_at.code == second.code
    assert history(supervisor, **scope(case, source)).row.location == first
    check = verify(
        **scan_args(supervisor, target(case, "staining", slide), label), location_id=second.pk
    )
    assert check.outcome == "matched"
    page = history(user, **scope(case, slide))
    assert page.row.handler == supervisor.username and page.row.location == second
    assert page.events[1].source == page.events[1].destination
    assert [event.station for event in page.events] == ["Microtomy", "Staining"]


def test_lookup_inactive_and_cancelled_item_is_only_an_observation(
    case, material, supervisor, billing
):
    bench = location(supervisor)
    previous = move(supervisor, case, material.uncut, bench)
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=material.uncut.pk,
        expected_revision=1,
        reason="No longer needed.",
    )
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Synthetic duplicate.")
    args = dict(actor=billing, token=lookup_token(billing), identifier=f"{case.number}-A2")
    first = lookup(**args)
    assert first.outcome == "found" and lookup(**args) == first
    event = CustodyEvent.objects.get(scan__isnull=False)
    assert event.actor == billing and event.handler is None and event.previous == previous
    assert event.source == event.destination == previous.destination
    assert event.occurred_at == event.scan.scanned_at and event.recorded_at >= event.occurred_at
    page = history(billing, **scope(case, material.uncut))
    assert page.row.handler == supervisor.username and page.row.location == bench
    assert not page.events[-1].handler and page.events[-1].outcome == "Found"
    assert Scan.objects.count() == 1


def test_unknown_and_case_only_have_no_item_or_endpoints(
    case, another_case, material, supervisor, caplog
):
    place = location(supervisor)
    unknown = "Private-unrecognized-label"
    target_case = target(case, "embedding", material.block)
    for value in [case.number, unknown]:
        lookup(actor=supervisor, token=lookup_token(supervisor), identifier=value)
    for value in [another_case.number, unknown]:
        verify(**scan_args(supervisor, target_case, value), location_id=place.pk)
    rows = list(CustodyEvent.objects.select_related("scan").order_by("pk"))
    assert len(rows) == 4 and [event.case_id for event in rows] == [
        case.pk,
        None,
        another_case.pk,
        None,
    ]
    assert [event.scan.outcome for event in rows] == ["found", "unknown", "mismatch", "unknown"]
    for event in rows:
        assert (
            not event.kind
            and not event.item_id
            and not event.source_id
            and not event.destination_id
        )
        assert not event.previous_id and not event.handler_id and event.actor == supervisor
        assert event.occurred_at == event.scan.scanned_at
        assert unknown not in str(event.__dict__) + str(event.scan.__dict__)
    audit = list(AuditEvent.objects.filter(action=RECORDED).values_list("after", flat=True))
    assert len(audit) == 4
    assert "patient" not in json.dumps(audit)
    assert unknown not in json.dumps(audit) + caplog.text


def test_mismatch_is_a_frozen_observation_of_the_other_item_only(
    case, another_case, material, supervisor, plain_assistant
):
    first = location(supervisor)
    second = location(supervisor, "OFFICE", "office")
    other = another_case.parts.get()
    expected = move(supervisor, case, material.part, first)
    observed = move(supervisor, another_case, other, second)
    selected = target(case, "grossing", material.part)
    wrong = verify(**scan_args(plain_assistant, selected, other.label), location_id=first.pk)
    assert wrong.outcome == "mismatch" and wrong.verified_at is None
    event = CustodyEvent.objects.get(scan__isnull=False)
    assert event.previous == observed and event.item_id == other.pk
    assert event.case_id == another_case.pk and event.scan.case_id == case.pk
    assert event.source == event.destination == observed.destination
    edit(supervisor, second, name="Changed")
    mine = history(supervisor, **scope(case, material.part))
    theirs = history(supervisor, **scope(another_case, other))
    assert len(mine.events) == 1 and mine.events[0].pk == expected.pk
    assert theirs.row.handler == supervisor.username and theirs.row.location.name == "Changed"
    assert theirs.events[-1].destination.name == second.name
    assert case.number not in str(theirs.events[-1])
    assert (
        AuditEvent.objects.get(action=RECORDED, object_id=event.pk).after["case"] == another_case.pk
    )


@pytest.mark.parametrize("change", ["move", "retire", "rename", "change_source"])
def test_a_stale_placement_keeps_the_committed_head_as_an_observation(
    change, case, material, supervisor, histotechnologist
):
    first = location(supervisor)
    second = location(supervisor, "OFFICE", "office")
    latest = move(supervisor, case, material.block, first)
    args = scan_args(
        histotechnologist, target(case, "embedding", material.block), f"{case.number}-A1"
    )
    args["location_id"] = second.pk
    if change == "move":
        latest = move(supervisor, case, material.block, second)
    elif change == "retire":
        edit(supervisor, second, is_active=False)
    elif change == "rename":
        edit(supervisor, second, name="Changed destination")
    else:
        edit(supervisor, first, name="Changed source")
    result = verify(**args)
    assert result.outcome == "stale" and result.verified_at is None
    assert verify(**args) == result
    event = CustodyEvent.objects.get(scan__isnull=False)
    assert event.previous == latest and event.source == event.destination
    assert event.source.location == latest.destination.location
    assert event.action == "observed" and not event.handler_id
    assert history(supervisor, **scope(case, material.block)).row.handler == supervisor.username


def test_invalid_placement_evidence_is_refused_before_scan(case, material, supervisor):
    place = location(supervisor)
    external = location(supervisor, "OUT", "external")
    retired = edit(supervisor, location(supervisor, "OLD"), is_active=False)
    selected = target(case, "embedding", material.block)
    args = scan_args(supervisor, selected, f"{case.number}-A1")
    for invalid in [True, -1, 2**63, str(place.pk), 2**62, external.pk, retired.pk]:
        with pytest.raises(ValidationError):
            verify(**args, location_id=invalid)
    original = signing.loads(args["token"], salt=submissions.SALT)
    prior = signing.dumps(original[:6], salt=submissions.SALT)
    with pytest.raises(ValidationError):
        verify(**(args | dict(token=prior, location_id=place.pk)))
    assert not Scan.objects.exists() and not CustodyEvent.objects.exists()
    assert verify(**(args | dict(token=prior))).outcome == "matched"
    assert not CustodyEvent.objects.get().destination_id


def test_retry_after_another_move_never_claims_the_original_place_is_current(
    case, material, supervisor
):
    place = location(supervisor)
    other = location(supervisor, "LATER", "storage")
    args = scan_args(supervisor, target(case, "embedding", material.block), f"{case.number}-A1")
    args["location_id"] = place.pk
    assert verify(**args).verified_at.code == place.code
    move(supervisor, case, material.block, other)
    retry = verify(**args)
    assert retry.outcome == "stale" and retry.verified_at is None and Scan.objects.count() == 1
    assert CustodyEvent.objects.count() == 2


def test_assembly_repeat_observes_only_and_subsequent_work_stays_current(
    case, material, supervisor, histotechnologist
):
    place = location(supervisor)
    other = location(supervisor, "OTHER")
    selected = target(case, "assembly")
    start(supervisor, case)
    label = f"{case.number}-A1-1"
    first = scan_args(supervisor, selected, label) | dict(location_id=place.pk)
    second = scan_args(histotechnologist, selected, label) | dict(location_id=other.pk)
    match = verify(**first)
    assert match.verified_at.code == place.code and verify(**first) == match
    duplicate = verify(**second)
    assert duplicate.outcome == "already" and duplicate.verified_at is None
    prior, observation = CustodyEvent.objects.order_by("pk")
    assert observation.previous == prior and observation.destination == prior.destination
    assert not observation.handler_id and observation.actor == histotechnologist
    progress = workspace(supervisor, **selected).assembly
    assert not progress.changed and progress.scanned == 1
    assert history(supervisor, **scope(case, material.slide)).row.handler == supervisor.username


def test_station_evidence_and_query_count_are_bounded_for_large_lists(
    case, material, supervisor, he
):
    location(supervisor)
    selected = target(case, "assembly")

    def read():
        start(supervisor, case)
        with CaptureQueriesContext(connection) as queries:
            page = workspace(supervisor, **selected)
            assert 0 < len(page.token) <= 512
        return len(queries)

    before = read()
    cut_slides(
        actor=supervisor,
        case_id=case.pk,
        cuts=[Cut(material.uncut.pk, 1, 40)],
        kind="initial",
        stain=he.pk,
    )
    assert read() == before <= 13
    key = 2**63 - 1
    token = submissions.issue(
        SimpleNamespace(pk=key),
        submissions.Selection("microtomy", key, "block", key),
        "a" * 64,
        key,
        locations="b" * 43,
        heads="c" * 43,
    )
    assert len(token) <= 512


def test_unresolved_stale_scan_keeps_only_the_attempt_and_the_prior_selection(
    case, material, supervisor
):
    bench = location(supervisor)
    args = scan_args(supervisor, target(case, "embedding", material.uncut), "Unresolved")
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=material.uncut.pk,
        expected_revision=1,
        reason="No longer needed.",
    )
    result = verify(**args, location_id=bench.pk)
    assert result.outcome == "stale" and result.item is None and result.verified_at is None
    event = CustodyEvent.objects.get()
    assert not event.item_id and not event.kind and not event.case_id
    assert not event.source_id and not event.destination_id and not event.handler_id
    assert event.scan.source_id == material.uncut.pk and event.scan.case_id == case.pk
    assert event.actor == supervisor and event.scan.outcome == "stale"


@pytest.mark.parametrize("label", ["A1", "A2", "unknown"])
def test_a_new_catalog_choice_was_never_offered_on_the_open_form(case, material, supervisor, label):
    location(supervisor)
    selected = target(case, "embedding", material.block)
    args = scan_args(supervisor, selected, f"{case.number}-{label}")
    new = location(supervisor, "NEW")
    with pytest.raises(ValidationError):
        verify(**args, location_id=new.pk)
    assert not Scan.objects.exists() and not CustodyEvent.objects.exists()


@pytest.mark.parametrize("ineligible", ["retired", "external"])
def test_hidden_at_draw_then_eligible_again_is_still_invalid(
    case, material, supervisor, ineligible
):
    location(supervisor)
    other = location(supervisor, "OTHER")
    if ineligible == "retired":
        other = edit(supervisor, other, is_active=False)
    else:
        other = edit(supervisor, other, kind="external")
    args = scan_args(supervisor, target(case, "embedding", material.block), f"{case.number}-A1")
    edit(supervisor, other, kind="bench", is_active=True)
    with pytest.raises(ValidationError, match="Review the location"):
        verify(**args, location_id=other.pk)
    assert not Scan.objects.exists() and not CustodyEvent.objects.exists()


def test_unrelated_location_edits_do_not_invalidate_a_choice_or_retry(case, material, supervisor):
    bench = location(supervisor)
    other = location(supervisor, "OTHER")
    args = scan_args(supervisor, target(case, "embedding", material.block), f"{case.number}-A1")
    renamed = edit(supervisor, other, name="Changed elsewhere")
    first = verify(**args, location_id=bench.pk)
    assert first.outcome == "matched" and first.verified_at.code == bench.code
    edit(supervisor, renamed, is_active=False)
    assert verify(**args, location_id=bench.pk) == first
    assert CustodyEvent.objects.get().destination.location == bench


@pytest.mark.parametrize("changed", [False, True])
def test_prior_digest_pages_preserve_exact_retries_and_blank_scans_only(
    case, material, supervisor, changed
):
    bench = location(supervisor)
    selected = target(case, "embedding", material.block)

    def old_page(args):
        fields = signing.loads(args["token"], salt=submissions.SALT)
        fields[6] = evidence.options((bench,))
        return args | {"token": signing.dumps(fields, salt=submissions.SALT)}

    args = scan_args(supervisor, selected, f"{case.number}-A1")
    pending = old_page(scan_args(supervisor, selected, f"{case.number}-A1"))
    earlier = verify(**args, location_id=bench.pk)
    later = location(supervisor, "NEW")
    if changed:
        edit(supervisor, bench, is_active=False)
    retry = verify(**old_page(args), location_id=bench.pk)
    if changed:
        assert retry.outcome == "stale" and retry.verified_at is None
    else:
        assert retry == earlier
    for post in (old_page(args), pending):
        with pytest.raises(ValidationError):
            verify(**post, location_id=later.pk)
    with pytest.raises(ValidationError, match="Review the location"):
        verify(**pending, location_id=bench.pk)
    assert Scan.objects.count() == CustodyEvent.objects.count() == 1
    assert verify(**pending).outcome == "matched"
    assert CustodyEvent.objects.latest("pk").destination.location == bench
