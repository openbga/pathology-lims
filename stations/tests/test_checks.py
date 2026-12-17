"""Identity only: a success, a refusal and a retry never change the material itself."""

import json

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from cases.models import Case
from cases.tests import issued
from core.models import AuditEvent
from histology.checking import record_checked, record_stained, reject_slide
from histology.models import Block, Slide
from histology.services import add_blocks, withdraw_block
from reports.tests.conftest import sign
from stations import selectors
from stations.models import Inventory, Scan
from stations.permissions import can_scan
from stations.selectors import lookup_token, workspace
from stations.services import SCANNED, lookup, start_inventory, verify
from stations.tests.helpers import scan, scan_args, target

pytestmark = pytest.mark.django_db


def test_grossing_expects_part_then_its_cassettes(case, parts, material, plain_assistant, patient):
    scope = target(case, "grossing", material.part)
    user = plain_assistant
    first = workspace(user, **scope)
    assert first.patient_id == patient.pk and first.expected == (first.source,)
    assert first.source.identifier == parts[0].label and first.confirmed is None
    before = timezone.now()
    wrong = scan(user, scope, parts[1].label)
    assert wrong.outcome == "mismatch" and wrong.confirmed is None
    assert wrong.item.identifier == parts[1].label
    assert workspace(user, **scope).expected == first.expected
    assert scan(user, scope, f"{case.number}-A1").outcome == "mismatch"
    part_args = scan_args(user, scope, parts[0].label)
    part = verify(**part_args)
    assert part.outcome == "matched" and part.confirmed
    assert verify(**part_args) == part
    second = workspace(user, **scope, confirmed=part.confirmed)
    assert [item.identifier for item in second.expected] == [
        f"{case.number}-A1",
        f"{case.number}-A2",
    ]
    assert scan(user, scope, parts[0].label, part.confirmed).outcome == "mismatch"
    match = scan(user, scope, f"{case.number}-A2", part.confirmed)
    assert match.outcome == "matched" and match.confirmed == part.confirmed
    assert match.item.pk == material.uncut.pk
    attempts = Scan.objects.filter(
        case=case, station="grossing", actor=user, source_kind="part", source_id=parts[0].pk
    )
    assert attempts.count() == 5 and attempts.filter(scanned_at__gte=before).count() == 5
    assert attempts.filter(confirmed_id=part.confirmed).count() == 2
    events = AuditEvent.objects.filter(action=SCANNED)
    assert events.count() == 5
    for attempt in attempts:
        event = events.get(object_type="stations.scan", object_id=str(attempt.pk))
        assert event.actor == user
        assert event.after["case"] == case.pk and event.after["outcome"] == attempt.outcome
        assert event.after["source_id"] == parts[0].pk and event.after["station"] == "grossing"
        assert "patient" not in json.dumps(event.after) and "identifier" not in event.after


def test_wrong_and_unknown_scans_preserve_the_same_step(
    case, material, another_case, histotechnologist, caplog
):
    user = histotechnologist
    scope = target(case, "microtomy", material.block)
    parent = scan(user, scope, f"{case.number}-A1")
    expected = workspace(user, **scope, confirmed=parent.confirmed).expected
    assert [item.pk for item in expected] == [material.slide.pk, material.aside.pk]
    other = another_case.parts.get()
    wrong = scan(user, scope, other.label, parent.confirmed)
    assert wrong.item.identifier == other.label and wrong.outcome == "mismatch"
    assert wrong.item.case_id == other.case_id and wrong.item.patient_id == another_case.patient_id
    assert Scan.objects.get(outcome="mismatch").scanned_case_id == other.case_id
    private = "Example-unrecognized-209398"
    unknown = scan(user, scope, private, wrong.confirmed)
    assert unknown.outcome == "unknown" and unknown.item is None
    stored = Scan.objects.get(outcome="unknown")
    assert stored.scanned_kind == "" and stored.scanned_id is stored.scanned_case_id is None
    event = AuditEvent.objects.get(action=SCANNED, object_id=str(stored.pk))
    assert private not in str(stored.__dict__) + str(event.__dict__) + caplog.text
    assert wrong.confirmed == parent.confirmed == unknown.confirmed
    assert workspace(user, **scope, confirmed=unknown.confirmed).expected == expected
    assert scan(user, scope, f"{case.number}-A-1", parent.confirmed).outcome == "mismatch"
    assert scan(user, scope, f"{case.number}-A1-1", parent.confirmed).outcome == "matched"
    assert scan(user, scope, f"{case.number}-A1-2", parent.confirmed).outcome == "matched"


def test_only_a_part_can_confirm_its_direct_slide(case, material, histotechnologist, supervisor):
    user = histotechnologist
    scope = target(case, "microtomy", material.part)
    wrong = scan(user, scope, f"{case.number}-A-1")
    assert wrong.outcome == "mismatch" and wrong.confirmed is None
    result = scan(user, scope, material.part.label)
    direct = workspace(user, **scope, confirmed=result.confirmed)
    assert [item.pk for item in direct.expected] == [material.direct.pk]
    block = target(case, "microtomy", material.block)
    for other, selection in [(supervisor, scope), (user, block)]:
        page = workspace(other, **selection, confirmed=result.confirmed)
        assert page.confirmed is None and page.expected == (page.source,)
    assert scan(user, scope, f"{case.number}-A1-1", result.confirmed).outcome == "mismatch"
    assert scan(user, scope, f"{case.number}-A-1", result.confirmed).outcome == "matched"


def test_embedding_is_for_the_selected_block_only(case, material, histotechnologist):
    user = histotechnologist
    scope = target(case, "embedding", material.block)
    page = workspace(user, **scope)
    assert page.source.identifier == f"{case.number}-A1"
    assert page.origin.identifier == material.part.label
    assert scan(user, scope, f"{case.number}-A2").outcome == "mismatch"
    result = scan(user, scope, f"{case.number}-A1")
    assert result.outcome == "matched" and result.confirmed is None
    assert Block.objects.get(pk=material.block.pk).revision == material.block.revision


def test_before_any_children_a_source_can_still_be_checked(case, material, parts, supervisor):
    for station, source, label in [
        ("grossing", parts[1], parts[1].label),
        ("microtomy", material.uncut, f"{case.number}-A2"),
        ("microtomy", parts[1], parts[1].label),
    ]:
        scope = target(case, station, source)
        reply = scan(supervisor, scope, label)
        page = workspace(supervisor, **scope, confirmed=reply.confirmed)
        assert reply.outcome == "matched" and page.confirmed
        assert not page.expected and not page.token
        with pytest.raises(ValidationError):
            scan(supervisor, scope, label, page.confirmed)


def test_staining_only_verifies_the_exact_slide(case, material, histotechnologist):
    user = histotechnologist
    before = list(Slide.objects.order_by("pk").values())
    for slide, suffix, parent in [
        (material.slide, "A1-1", "A1"),
        (material.direct, "A-1", "A"),
    ]:
        scope = target(case, "staining", slide)
        code = f"{case.number}-{suffix}"
        page = workspace(user, **scope)
        assert (
            page.source.identifier == code and page.origin.identifier == f"{case.number}-{parent}"
        )
        assert scan(user, scope, suffix).outcome == "unknown"
        assert scan(user, scope, f"{case.number}-A1-2").outcome == "mismatch"
        assert scan(user, scope, code).outcome == "matched"
    with pytest.raises(Case.DoesNotExist):
        workspace(user, **target(case, "staining", material.aside))
    assert list(Slide.objects.order_by("pk").values()) == before
    args = dict(actor=user, case_id=case.pk, slides=[material.slide.pk])
    with pytest.raises(ValidationError):
        record_checked(**args)
    record_stained(**args)
    record_checked(**args)
    with pytest.raises(ValidationError):
        record_checked(**args)


@pytest.mark.parametrize(
    "role, allowed",
    [
        ("pathologist", {"grossing"}),
        ("pathologists_assistant", {"grossing"}),
        ("histotechnologist", {"embedding", "microtomy", "staining", "assembly"}),
        ("client_services", set()),
        ("billing", set()),
        ("cytotechnologist", set()),
        ("portal", set()),
        ("superuser", set()),
        ("admin", {"grossing", "embedding", "microtomy", "staining", "assembly"}),
    ],
)
def test_roles_for_reads_and_writes(role, allowed, case, material, make_user, clinic, supervisor):
    if role == "portal":
        user = make_user("other", client=clinic)
    elif role == "superuser":
        user = make_user("other", is_superuser=True, is_staff=True)
    else:
        user = make_user("other", role)
    for station, source in [
        ("grossing", material.part),
        ("embedding", material.block),
        ("microtomy", material.part),
        ("staining", material.slide),
        ("assembly", case),
    ]:
        scope = target(case, station, source)
        assert can_scan(user, station) is (station in allowed)
        if station in allowed:
            page = workspace(user, **scope)
            if station == "assembly":
                start_inventory(actor=user, case_id=case.pk, token=page.assembly.start_token)
            assert scan(user, scope, page.expected[0].identifier).outcome == "matched"
        else:
            with pytest.raises(PermissionDenied):
                workspace(user, **scope)
            token = workspace(supervisor, **scope).token
            with pytest.raises(PermissionDenied):
                verify(actor=user, token=token, identifier=case.number, **scope)
            if station == "assembly":
                with pytest.raises(PermissionDenied):
                    start_inventory(actor=user, case_id=case.pk, token=token)
    assert Scan.objects.count() == len(allowed)


def test_evidence_is_bound_to_actor_station_case_source_and_action(
    case, material, another_case, histotechnologist, supervisor
):
    scope = target(case, "embedding", material.block)
    args = scan_args(supervisor, scope, f"{case.number}-A1")
    for change in [
        {"actor": histotechnologist},
        {"case_id": another_case.pk},
        {"station": "microtomy"},
        {"item_id": material.uncut.pk},
        {"token": ""},
        {"token": args["token"][:-1]},
        {"token": lookup_token(supervisor)},
        {"token": None},
        {"token": "x" * 513},
    ]:
        with pytest.raises(ValidationError):
            verify(**(args | change))
    with pytest.raises(Case.DoesNotExist):
        workspace(supervisor, **(scope | {"case_id": another_case.pk}))
    for change in [{"item_id": True}, {"case_id": 2**63}, {"kind": "case"}]:
        with pytest.raises(Case.DoesNotExist):
            verify(**(args | change))
    with pytest.raises(ValidationError):
        start_inventory(actor=supervisor, case_id=case.pk, token=args["token"])
    assert not Scan.objects.exists() and not Inventory.objects.exists()


def test_addition_invalidates_old_source_and_child_forms(case, material, supervisor):
    scope = target(case, "grossing", material.part)
    args = scan_args(supervisor, scope, material.part.label)
    original = scan_args(supervisor, scope, material.part.label)
    accepted = verify(**original)
    assert verify(**original) == accepted
    child = scan_args(supervisor, scope, f"{case.number}-A1", accepted.confirmed)
    add_blocks(
        actor=supervisor,
        case_id=case.pk,
        part_id=material.part.pk,
        first_number=3,
        blocks=["Third block"],
    )
    assert verify(**original).outcome == "stale"
    assert Scan.objects.count() == 1
    for submission in (args, child):
        result = verify(**submission)
        assert result.outcome == "stale" and result.confirmed is None
    assert workspace(supervisor, **scope, confirmed=accepted.confirmed).confirmed is None
    assert Scan.objects.filter(outcome="stale").count() == 2


def test_rejected_and_withdrawn_identifiers_remain_historical(case, material, supervisor):
    for scope, label in [
        (target(case, "embedding", material.uncut), f"{case.number}-A2"),
        (target(case, "staining", material.slide), f"{case.number}-A1-1"),
    ]:
        posted = scan_args(supervisor, scope, label)
        if scope["kind"] == "block":
            withdraw_block(
                actor=supervisor,
                case_id=case.pk,
                block_id=material.uncut.pk,
                expected_revision=1,
                reason="Synthetic withdrawal.",
            )
        else:
            reject_slide(
                actor=supervisor,
                case_id=case.pk,
                slide_id=material.slide.pk,
                expected_revision=1,
                reason="Synthetic rejection.",
                to_cut_again=False,
            )
        assert verify(**posted).outcome == "stale"
        with pytest.raises(Case.DoesNotExist):
            workspace(supervisor, **scope)
        found = lookup(actor=supervisor, token=lookup_token(supervisor), identifier=label)
        assert found.item.pk == scope["item_id"]
    for station, source, code, old in [
        ("grossing", material.part, "A", "A2"),
        ("microtomy", material.block, "A1", "A1-1"),
    ]:
        scope = target(case, station, source)
        passed = scan(supervisor, scope, f"{case.number}-{code}")
        assert (
            scan(supervisor, scope, f"{case.number}-{old}", passed.confirmed).outcome == "mismatch"
        )


def test_scope_exclusion_also_removes_descendants(case, material, supervisor, monkeypatch):
    scopes = [
        target(case, "grossing", material.part),
        target(case, "embedding", material.block),
        target(case, "microtomy", material.block),
        target(case, "staining", material.direct),
    ]
    forms = [scan_args(supervisor, scope, material.part.label) for scope in scopes]
    original = selectors._eligible_parts
    monkeypatch.setattr(
        selectors,
        "_eligible_parts",
        lambda pk, station: original(pk, station).exclude(pk=material.part.pk),
    )
    for scope, form in zip(scopes, forms, strict=True):
        with pytest.raises(Case.DoesNotExist):
            workspace(supervisor, **scope)
        assert verify(**form).outcome == "stale"
    assert not workspace(supervisor, **target(case, "assembly")).expected


@pytest.mark.parametrize("closed", ["cancelled", "signed_out"])
def test_closed_cases_refuse_station_work_and_retain_record_lookup(
    closed, drafted, signer, supervisor, renderer
):
    case = drafted
    part = case.parts.first()
    scope = target(case, "grossing", part)
    submit = scan_args(supervisor, scope, part.label)
    if closed == "cancelled":
        issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Synthetic duplicate.")
    else:
        sign(signer, case)
    with pytest.raises(ValidationError) as refused:
        verify(**submit)
    assert refused.value.code == "closed"
    with pytest.raises(Case.DoesNotExist):
        workspace(supervisor, **scope)
    assert not Scan.objects.exists()
    result = lookup(actor=supervisor, token=lookup_token(supervisor), identifier=part.label)
    assert result.item.pk == part.pk and result.item.cancelled == (closed == "cancelled")


def test_work_and_scan_read_no_marked_fields(case, material, plain_assistant):
    scope = target(case, "grossing", material.part)
    with CaptureQueriesContext(connection) as queries:
        scan(plain_assistant, scope, material.part.label)
    sql = " ".join(query["sql"] for query in queries)
    for forbidden in [
        "container_label",
        "birth_date",
        "family_name",
        "age_value",
        "clinical_history",
    ]:
        assert forbidden not in sql
