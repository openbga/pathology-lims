"""Synthetic administrative identifiers shared by cytology and the existing bench."""

import json

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from cases.tests.issued import cancel_case, correct_part, move_case
from catalog.selectors import current_revision
from catalog.services import update_stain
from core.models import AuditEvent
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from histology import microtomy, services
from histology.checking import record_checked, record_stained, reject_slide
from histology.cytology import preparation_options, record_cell_block, record_direct
from histology.microtomy import Cut, cut_again, cut_slides, prepare_from_part
from histology.models import CYTOLOGY_KINDS, CYTOLOGY_ONLY, Block, Grossing, Slide
from histology.selectors import case_blocks, case_slides, slide_by_identifier
from histology.services import correct_grossing, gross_part, withdraw_block
from labels.selectors import label_options
from patients.services import create_patient
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from stations.selectors import lookup_token, workspace
from stations.services import lookup
from stations.tests.helpers import scan, target

pytestmark = pytest.mark.django_db


def options(user, part):
    return preparation_options(user, part.case_id)[part.pk]


def direct_args(user, part, stain, kind="cytospin"):
    return dict(
        actor=user,
        case_id=part.case_id,
        part_id=part.pk,
        evidence=options(user, part).direct_evidence,
        stain_revision_id=current_revision(stain).pk,
        kind=kind,
    )


def block_args(user, part):
    return dict(
        actor=user,
        case_id=part.case_id,
        part_id=part.pk,
        evidence=options(user, part).block_evidence,
        content_note="Example A",
    )


def withdraw(actor, part, block):
    return withdraw_block(
        actor=actor,
        case_id=part.case_id,
        block_id=block.pk,
        expected_revision=block.revision,
        reason="Incorrect block entry.",
    )


def test_independent_numbers_history_and_audit(screener, cyto_parts, histotechnologist, he):
    a, b = cyto_parts
    case_id = a.case_id
    first = record_direct(**direct_args(screener, a, he, "smear"))
    cell = record_cell_block(**block_args(screener, a))
    (child,) = cut_slides(
        actor=histotechnologist,
        case_id=case_id,
        cuts=[Cut(cell.pk, 1, 1)],
        kind="initial",
        stain=he,
    )
    for number, kind in enumerate(("touch", "smear"), 2):
        prepare_from_part(
            actor=histotechnologist,
            case_id=case_id,
            part_id=a.pk,
            first=number,
            count=1,
            kind=kind,
            stain=he,
        )
    fourth = record_direct(**direct_args(screener, a, he, "cytospin"))
    fifth = record_direct(**direct_args(screener, a, he, "liquid_based"))
    other = record_direct(**direct_args(screener, b, he))
    second_cell = record_cell_block(**block_args(screener, b))
    assert (first.number, cell.number, child.number, other.number, second_cell.number) == (1,) * 5
    assert (fourth.number, fifth.number) == (4, 5)
    assert not Grossing.objects.exists()
    assert child.block_id == cell.pk and child.part_id == a.pk
    assert child.cut_by == histotechnologist
    assert cell.created_by == screener and first.cut_by == screener
    assert [b.code for b in case_blocks(screener, case_id)] == ["A1", "B1"]
    slides = {s.code: s for s in case_slides(screener, case_id)}
    assert set(slides) == {"A-1", "A-2", "A-3", "A-4", "A-5", "B-1", "A1-1"}
    assert slides["A-5"].kind_label == "Liquid-based preparation"
    assert slides["A-4"].kind_label == "Cytospin"
    assert slides["A-2"].kind_label == "Touch preparation"
    matched, message = slide_by_identifier(slides.values(), a.case.number, "A-1")
    assert message is None and matched.pk == first.pk
    events = AuditEvent.objects.filter(action__in=("slide.cut", "block.created"))
    assert events.count() == 9
    event = events.get(object_id=str(fourth.pk), action="slide.cut")
    assert event.actor == screener and event.after["slide"] == "A-4"
    assert (
        event.after["kind"] == fourth.kind
        and event.after["stain_revision"] == fourth.stain_revision_id
    )
    assert event.after["part"] == a.pk and event.after["block"] is None
    event = events.get(object_id=str(cell.pk), action="block.created")
    assert event.actor == screener and event.after["block"] == "A1" and event.after["part"] == a.pk
    payload = json.dumps(list(events.values("before", "after", "reason")))
    assert all(
        value not in payload for value in ("patient", "Zzcasefamily", "Qqcasegiven", a.site_text)
    )


def test_existing_label_lookup_stations_and_checks(
    screener, cyto_case, cyto_parts, he, histotechnologist
):
    part = cyto_parts[0]
    user = histotechnologist
    slide = record_direct(**direct_args(screener, part, he, "liquid_based"))
    block = record_cell_block(**block_args(screener, part))
    slide_id, block_id = f"{cyto_case.number}-A-1", f"{cyto_case.number}-A1"
    assert [(s.identifier, s.stain) for s in label_options(user, cyto_case.pk, "slide").items] == [
        (slide_id, he.code)
    ]
    assert [b.identifier for b in label_options(user, cyto_case.pk, "cassette").items] == [block_id]
    for identifier, item in ((slide_id, slide), (block_id, block)):
        found = lookup(actor=screener, token=lookup_token(screener), identifier=identifier)
        assert found.outcome == "found" and found.item.pk == item.pk
        assert found.item.patient_id == cyto_case.patient_id
    assert scan(user, target(cyto_case, "embedding", block), block_id).outcome == "matched"
    selection = target(cyto_case, "microtomy", part)
    confirmed = scan(user, selection, part.label).confirmed
    assert scan(user, selection, slide_id, confirmed).outcome == "matched"
    assert scan(user, target(cyto_case, "staining", slide), slide_id).outcome == "matched"
    assembly = workspace(user, **target(cyto_case, "assembly"))
    assert [item.identifier for item in assembly.expected] == [slide_id]
    step = dict(actor=user, case_id=cyto_case.pk, slides=[slide.pk])
    record_stained(**step)
    record_checked(**step)
    slide.refresh_from_db()
    assert slide.checked_by == slide.stained_by == user


def test_roles_are_specific_to_recording(make_user, screener, cyto_parts, he, clinic):
    part = cyto_parts[0]
    direct, block = direct_args(screener, part, he), block_args(screener, part)
    for other in (
        make_user("histologist", "histotechnologist"),
        make_user("supervisor", "supervisor"),
        make_user("doctor", "pathologist"),
        make_user("assistant", "pathologists_assistant"),
        make_user("portal", client=clinic),
        make_user("unassigned", is_superuser=True),
    ):
        with pytest.raises(PermissionDenied):
            preparation_options(other, part.case_id)
        with pytest.raises(PermissionDenied):
            record_direct(**(direct | {"actor": other}))
        with pytest.raises(PermissionDenied):
            record_cell_block(**(block | {"actor": other}))
    assert not Block.objects.exists() and not Slide.objects.exists()
    admin = make_user("admin", "admin")
    slide = record_direct(**direct_args(admin, part, he, "smear"))
    cell = record_cell_block(**block_args(admin, part))
    assert slide.cut_by == admin and cell.created_by == admin
    work = dict(actor=screener, case_id=part.case_id)
    with pytest.raises(PermissionDenied):
        prepare_from_part(**work, part_id=part.pk, kind="smear", first=2, count=1, stain=he)
    with pytest.raises(PermissionDenied):
        cut_slides(**work, cuts=[Cut(cell.pk, 1, 1)], kind="initial", stain=he)
    for step in (record_stained, record_checked):
        with pytest.raises(PermissionDenied):
            step(**work, slides=[slide.pk])
    with pytest.raises(PermissionDenied):
        withdraw(screener, part, cell)
    with pytest.raises(PermissionDenied):
        gross_part(
            **work,
            part_id=part.pk,
            submission="entire",
            tissue_kept=False,
            description="Example gross record.",
            blocks=["Example B"],
        )
    with pytest.raises(PermissionDenied):
        label_options(screener, part.case_id, "slide")


def test_removed_role_invalidates_both_actions(screener, cyto_parts, he):
    part = cyto_parts[0]
    direct, block = direct_args(screener, part, he), block_args(screener, part)
    screener.groups.clear()
    with pytest.raises(PermissionDenied):
        record_direct(**direct)
    with pytest.raises(PermissionDenied):
        record_cell_block(**block)
    assert not Block.objects.exists() and not Slide.objects.exists()


def test_only_workflow_and_correct_parent_and_action(screener, cyto_parts, parts, he, make_user):
    a, b = cyto_parts
    other = make_user("another", "cytotechnologist")
    direct, cell = direct_args(screener, a, he), block_args(screener, a)
    assert not preparation_options(screener, parts[0].case_id)
    wrong_case = dict(case_id=parts[0].case_id, part_id=parts[0].pk)
    for action, values in ((record_direct, direct), (record_cell_block, cell)):
        for changes in (
            {"part_id": b.pk},
            {"part_id": parts[0].pk},
            wrong_case,
            {"actor": other},
            {"evidence": ""},
            {"evidence": False},
            {"evidence": values["evidence"] + "0"},
        ):
            with pytest.raises(ValidationError):
                action(**(values | changes))
    with pytest.raises(ValidationError):
        record_cell_block(**(cell | {"evidence": direct["evidence"]}))
    with pytest.raises(ValidationError):
        record_direct(**(direct | {"evidence": cell["evidence"]}))
    for kind in ("touch", "initial", "unstained", "recut", "other", None, False):
        with pytest.raises(ValidationError, match="kind"):
            record_direct(**(direct | {"kind": kind}))
    for value in ("", " ", "x" * 201, "x\0", None, 1):
        with pytest.raises(ValidationError, match="content_note"):
            record_cell_block(**(cell | {"content_note": value}))
    assert not Slide.objects.exists() and not Block.objects.exists()


def test_general_actions_cannot_add_new_kinds(histotechnologist, parts, cyto_parts, he):
    for part in (parts[0], cyto_parts[0]):
        for kind in CYTOLOGY_ONLY:
            with pytest.raises(ValidationError, match="kind"):
                prepare_from_part(
                    actor=histotechnologist,
                    case_id=part.case_id,
                    part_id=part.pk,
                    kind=kind,
                    first=1,
                    count=1,
                    stain=he,
                )
            with pytest.raises(ValidationError, match="kind"), transaction.atomic():
                microtomy.cut_ordered_locked(
                    actor=histotechnologist,
                    part=part,
                    block=None,
                    kind=kind,
                    revision=current_revision(he),
                    first=1,
                )
    assert not Slide.objects.exists()


def test_revised_and_retired_stains_and_control_requirements(
    screener, cyto_parts, pas, supervisor, histotechnologist
):
    part = cyto_parts[0]
    direct = direct_args(screener, part, pas)
    revised = update_stain(
        actor=supervisor,
        stain_id=pas.pk,
        expected_revision=pas.revision,
        name="Changed example",
        needs_control=True,
        reason="Revised catalog entry.",
    )
    for invalid in (None, True, "0", 2**63, revised.pk + 10000, direct["stain_revision_id"]):
        with pytest.raises(ValidationError):
            record_direct(**(direct | {"stain_revision_id": invalid}))
    assert not Slide.objects.exists()
    slide = record_direct(**direct_args(screener, part, revised))
    assert slide.stain_revision_id == current_revision(revised).pk
    waiting = direct_args(screener, part, revised)
    update_stain(
        actor=supervisor,
        stain_id=pas.pk,
        expected_revision=revised.revision,
        is_active=False,
        reason="Retired catalog entry.",
    )
    with pytest.raises(ValidationError, match="active stain"):
        record_direct(**waiting)
    args = dict(actor=histotechnologist, case_id=part.case_id, slides=[slide.pk])
    record_stained(**args)
    with pytest.raises(ValidationError, match="control"):
        record_checked(**args)
    assert "Changed example" in case_slides(screener, part.case_id)[0].stain


@pytest.mark.parametrize("kind", CYTOLOGY_KINDS)
def test_reserved_replacement_is_a_new_identity_of_the_same_kind(
    screener, cyto_parts, he, histotechnologist, monkeypatch, kind
):
    part = cyto_parts[0]
    direct = direct_args(screener, part, he, kind)
    original = record_direct(**direct)
    with pytest.raises(ValidationError):
        record_direct(**direct)
    reject_slide(
        actor=histotechnologist,
        case_id=part.case_id,
        slide_id=original.pk,
        expected_revision=original.revision,
        reason="Incorrect entry.",
        to_cut_again=True,
    )
    later = direct_args(screener, part, he)
    monkeypatch.setattr(microtomy, "MAX_SLIDE_NUMBER", 2)
    offered = options(screener, part)
    assert not offered.direct_evidence and "reserved" in offered.slide_reason
    with pytest.raises(ValidationError, match="waiting"):
        record_direct(**later)
    args = dict(case_id=part.case_id, slide_id=original.pk, first=2, stain=he)
    with pytest.raises(PermissionDenied):
        cut_again(actor=screener, **args)
    replacement = cut_again(actor=histotechnologist, **args)
    assert replacement.replaces_id == original.pk and replacement.kind == kind
    assert replacement.number == 2 and replacement.part_id == part.pk and not replacement.block_id
    assert not options(screener, part).direct_evidence
    old, new = case_slides(screener, part.case_id)
    assert old.rejected and old.replaced_by == "A-2" and new.replaces == "A-1"
    assert AuditEvent.objects.get(action="slide.cut_again").after["replaces"] == original.pk


def test_withdrawal_keeps_the_number_and_a_block_in_use_stays_active(
    screener, cyto_parts, he, assistant, histotechnologist
):
    part = cyto_parts[0]
    first = block_args(screener, part)
    old = record_cell_block(**first)
    with pytest.raises(ValidationError):
        record_cell_block(**first)
    stale = block_args(screener, part)
    withdraw(assistant, part, old)
    with pytest.raises(ValidationError):
        record_cell_block(**stale)
    new = record_cell_block(**block_args(screener, part))
    assert new.number == 2
    cut_slides(
        actor=histotechnologist,
        case_id=part.case_id,
        cuts=[Cut(new.pk, 1, 1)],
        kind="initial",
        stain=he,
    )
    with pytest.raises(ValidationError, match="cannot be withdrawn"):
        withdraw(assistant, part, new)
    rows = case_blocks(screener, part.case_id)
    assert [(row.code, row.withdrawn) for row in rows] == [("A1", True), ("A2", False)]
    assert [item.pk for item in label_options(assistant, part.case_id, "cassette").items] == [
        new.pk
    ]


def test_hold_rejection_and_cancellation_recheck_the_exact_part(
    screener, cyto_parts, cyto_case, accessioner, reason, he
):
    a, b = cyto_parts
    pending = block_args(screener, a)
    issue = raised(accessioner, cyto_case, reason, a)
    assert not options(screener, a).block_evidence and options(screener, b).block_evidence
    with pytest.raises(ValidationError, match="hold"):
        record_cell_block(**pending)
    record_direct(**direct_args(screener, a, he))
    record_cell_block(**block_args(screener, b))
    direct = direct_args(screener, a, he)
    decided(accessioner, issue, "reject", reviewed_material=True)
    offered = options(screener, a)
    assert not offered.direct_evidence and not offered.block_evidence
    for action, args in ((record_direct, direct), (record_cell_block, pending)):
        with pytest.raises(ValidationError, match="rejected"):
            action(**args)
    assert case_slides(screener, cyto_case.pk)[0].part_rejected
    remaining = direct_args(screener, b, he), block_args(screener, b)
    cancel_case(actor=accessioner, case_id=cyto_case.pk, reason="Example cancellation.")
    assert preparation_options(screener, cyto_case.pk) == {}
    for action, args in zip((record_direct, record_cell_block), remaining, strict=True):
        with pytest.raises(ValidationError) as refused:
            action(**args)
        assert refused.value.code == "closed"


def test_case_moves_and_source_correction_invalidate_both_actions(
    screener, cyto_parts, supervisor, he, female
):
    part = cyto_parts[0]
    other = create_patient(actor=supervisor, sex=female, family_name="Fictionalex")
    case = part.case
    direct, cell = direct_args(screener, part, he), block_args(screener, part)
    for to in (other.pk, case.patient_id):
        move_case(actor=supervisor, case_id=case.pk, to_patient=to, reason="Correct case link.")
        for action, values in ((record_direct, direct), (record_cell_block, cell)):
            with pytest.raises(ValidationError) as refused:
                action(**values)
            assert refused.value.code == "stale"
    direct, cell = direct_args(screener, part, he), block_args(screener, part)
    correct_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=part.pk,
        site_text="Revised example",
        reason="Correct source.",
    )
    for action, values in ((record_direct, direct), (record_cell_block, cell)):
        with pytest.raises(ValidationError) as refused:
            action(**values)
        assert refused.value.code == "stale"
    assert not Block.objects.exists() and not Slide.objects.exists()


def test_material_and_audit_rollback_together(screener, cyto_parts, he, monkeypatch):
    part = cyto_parts[0]
    for module, action, args in (
        (microtomy, record_direct, direct_args(screener, part, he)),
        (services, record_cell_block, block_args(screener, part)),
    ):
        record = module.record_event

        def fail(record=record, **kwargs):
            record(**kwargs)
            raise RuntimeError("Audit failure.")

        monkeypatch.setattr(module, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit failure"):
            action(**args)
    assert not Block.objects.exists() and not Slide.objects.exists()
    assert not AuditEvent.objects.filter(action__in=("block.created", "slide.cut")).exists()


def test_no_contradictory_gross_only_and_active_cell_block(screener, cyto_parts, assistant):
    a, b = cyto_parts
    record_cell_block(**block_args(screener, a))
    gross = dict(
        actor=assistant,
        case_id=a.case_id,
        description="Example gross record.",
        tissue_kept=False,
        submission="none",
    )
    with pytest.raises(ValidationError, match="has blocks"):
        gross_part(**gross, part_id=a.pk, first_number=2)
    record, made = gross_part(**(gross | {"submission": "entire"}), part_id=a.pk, first_number=2)
    assert not made and record.part_id == a.pk
    with pytest.raises(ValidationError, match="has blocks"):
        correct_grossing(
            **gross,
            part_id=a.pk,
            expected_revision=record.revision,
            inking="",
            decalcification="",
            reason="Example correction.",
        )
    stale = block_args(screener, b)
    gross_part(**gross, part_id=b.pk)
    assert not options(screener, b).block_evidence
    with pytest.raises(ValidationError, match="gross examination only"):
        record_cell_block(**stale)
