"""Gynecologic slides use the preparation saved for their own part."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from cases.models import Case
from cases.numbering import take_number
from cases.tests.issued import cancel_case, move_case
from catalog.models import CaseKind, CaseType
from catalog.selectors import current_revision
from core.models import AuditEvent
from cytology.gynecology import record_history
from cytology.tests.conftest import screener as screener
from cytology.tests.test_gynecology_history import form
from cytology.tests.test_gynecology_history import gynecology_case as gynecology_case
from histology import microtomy
from histology.checking import reject_slide
from histology.cytology import preparation_options, record_cell_block, record_direct
from histology.microtomy import cut_again, cut_ordered_locked, prepare_from_part
from histology.models import Block, Grossing, Slide
from histology.selectors import case_slides
from histology.services import add_blocks
from histology.tests.helpers import accession_case
from histology.tests.test_cytology import block_args, direct_args, options
from histology.tests.test_cytology_storage import insert_block, insert_slide
from labels.selectors import label_options
from patients.services import create_patient
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, gross, raised

pytestmark = pytest.mark.django_db


@pytest.fixture
def recorded_parts(accessioner, gynecology_case):
    a, b = gynecology_case.parts.order_by("sequence")
    details = form(accessioner, gynecology_case)
    details["preparations"][b.pk] = "liquid_based"
    record_history(**details, treatment="Example history")
    return a, b


def reject(actor, slide):
    reject_slide(
        actor=actor,
        case_id=slide.part.case_id,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason="Example correction.",
        to_cut_again=True,
    )


def test_accession_cannot_include_material_before_its_route_is_recorded(gynecology_case, assistant):
    # Case AFTER INSERT triggers run after the last insert in this statement.
    with (
        pytest.raises(IntegrityError) as refused,
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        year, sequence, number = take_number(gynecology_case.case_type.prefix, timezone.now())
        cursor.execute(
            """
            WITH added AS (
                INSERT INTO cases_case
                SELECT (jsonb_populate_record(c, jsonb_build_object(
                    'id', nextval(pg_get_serial_sequence('cases_case', 'id')),
                    'submission_id', %s::uuid, 'year', %s, 'sequence', %s, 'number', %s::text
                ))).* FROM cases_case c WHERE c.id = %s RETURNING id
            ), source AS (
                INSERT INTO cases_part
                SELECT (jsonb_populate_record(p, jsonb_build_object(
                    'id', nextval(pg_get_serial_sequence('cases_part', 'id')), 'case_id', added.id
                ))).* FROM cases_part p CROSS JOIN added WHERE p.id = %s RETURNING id
            )
            INSERT INTO histology_block
                (part_id, number, content_note, created_at, created_by_id,
                 revision, withdrawn_reason)
            SELECT id, 1, 'Example', now(), %s, 1, '' FROM source
            """,
            [
                uuid4(),
                year,
                sequence,
                number,
                gynecology_case.pk,
                gynecology_case.parts.first().pk,
                assistant.pk,
            ],
        )
    assert refused.value.__cause__.diag.constraint_name == "histology_gynecology_accession"
    assert Case.objects.count() == 1 and not Block.objects.exists()


def test_no_preparation_means_no_direct_or_ordinary_material(
    gynecology_case, screener, assistant, histotechnologist, he
):
    part = gynecology_case.parts.first()
    offered = options(screener, part)
    assert not offered.direct_kind and not offered.direct_evidence and not offered.block_evidence
    assert "history" in offered.slide_reason
    with pytest.raises(ValidationError, match="history"):
        record_direct(**direct_args(screener, part, he, "smear"))
    with pytest.raises(IntegrityError, match="preparation"), transaction.atomic():
        insert_slide(part, screener, current_revision(he), kind="smear")
    for blocks in ([], ["Sample"]):
        with pytest.raises(ValidationError, match="direct slides"):
            gross(assistant, part, blocks)
    with pytest.raises(ValidationError, match="direct slides"):
        add_blocks(
            actor=assistant, case_id=part.case_id, part_id=part.pk, first_number=1, blocks=["A"]
        )
    for submission in ("none", "entire", "representative"):
        with pytest.raises(IntegrityError, match="direct slides"), transaction.atomic():
            Grossing.objects.create(
                part=part,
                grossed_by=assistant,
                description="Example",
                tissue_kept=False,
                submission=submission,
            )
    with pytest.raises(IntegrityError, match="direct slides"), transaction.atomic():
        insert_block(part, histotechnologist)
    assert (
        not Slide.objects.exists() and not Grossing.objects.exists() and not Block.objects.exists()
    )


def test_recorded_preparation_only_through_the_cytotechnologist_action(
    recorded_parts, screener, he, histotechnologist, supervisor, make_user, clinic
):
    a, b = recorded_parts
    args = direct_args(screener, a, he, "smear")
    revision = current_revision(he)
    for other in (histotechnologist, supervisor, make_user("portal", client=clinic)):
        with pytest.raises(PermissionDenied):
            preparation_options(other, a.case_id)
        with pytest.raises(PermissionDenied):
            record_direct(**(args | {"actor": other}))
        with pytest.raises(IntegrityError, match="who recorded"), transaction.atomic():
            insert_slide(a, other, revision, kind="smear")
    for kind in ("touch", "smear"):
        with pytest.raises(ValidationError, match="direct slides"):
            prepare_from_part(
                actor=histotechnologist,
                case_id=a.case_id,
                part_id=a.pk,
                first=1,
                count=1,
                stain=he,
                kind=kind,
            )
        with pytest.raises(ValidationError, match="direct slides"), transaction.atomic():
            cut_ordered_locked(
                actor=histotechnologist, part=a, block=None, kind=kind, revision=revision, first=1
            )
    with pytest.raises(ValidationError, match="direct slides"):
        record_cell_block(**block_args(screener, a))
    for part, allowed in ((a, "smear"), (b, "liquid_based")):
        offered = options(screener, part)
        assert offered.direct_kind == allowed and offered.direct_evidence
        assert not offered.block_evidence and offered.block_reason
        for wrong in {"smear", "liquid_based", "cytospin", "touch"} - {allowed}:
            with pytest.raises(ValidationError, match="kind"):
                record_direct(**direct_args(screener, part, he, wrong))
            with pytest.raises(IntegrityError, match="preparation"), transaction.atomic():
                insert_slide(part, screener, revision, kind=wrong)
    assert not Slide.objects.exists() and not Block.objects.exists()
    admin = make_user("administrator", "admin")
    first = record_direct(**args)
    second = record_direct(**direct_args(admin, a, he, "smear"))
    liquid = record_direct(**direct_args(screener, b, he, "liquid_based"))
    assert [s.number for s in (first, second, liquid)] == [1, 2, 1]
    assert second.cut_by == admin and liquid.cut_by == first.cut_by == screener
    assert [(s.code, s.kind) for s in case_slides(screener, a.case_id)] == [
        ("A-1", "smear"),
        ("A-2", "smear"),
        ("B-1", "liquid_based"),
    ]
    labels = label_options(histotechnologist, a.case_id, "slide").items
    assert [s.identifier for s in labels] == [f"{a.case.number}-{x}" for x in ("A-1", "A-2", "B-1")]
    events = AuditEvent.objects.filter(action="slide.cut")
    assert events.count() == 3
    event = events.get(object_id=str(liquid.pk))
    assert event.actor == screener and event.after["part"] == b.pk and event.after["block"] is None
    assert event.after["kind"] == "liquid_based" and event.after["slide"] == "B-1"
    assert "patient" not in str(event.after) and "Example history" not in str(event.after)


@pytest.mark.parametrize(("index", "kind"), [(0, "smear"), (1, "liquid_based")])
def test_replacement_reserves_a_number_and_keeps_its_kind(
    recorded_parts, index, kind, screener, he, histotechnologist, monkeypatch
):
    part = recorded_parts[index]
    original = record_direct(**direct_args(screener, part, he, kind))
    reject(histotechnologist, original)
    with pytest.raises(IntegrityError, match="revision"), transaction.atomic():
        Slide.objects.filter(pk=original.pk).update(revision=1)
    pending = direct_args(screener, part, he, kind)
    monkeypatch.setattr(microtomy, "MAX_SLIDE_NUMBER", 2)
    offered = options(screener, part)
    assert not offered.direct_evidence and "reserved" in offered.slide_reason
    with pytest.raises(ValidationError, match="waiting"):
        record_direct(**pending)
    args = dict(case_id=part.case_id, slide_id=original.pk, first=2, stain=he)
    with pytest.raises(PermissionDenied):
        cut_again(actor=screener, **args)
    insert = partial(
        insert_slide, part, revision=current_revision(he), number=2, replaces=original.pk
    )
    with pytest.raises(IntegrityError, match="who recorded"), transaction.atomic():
        insert(actor=screener, kind=kind)
    with pytest.raises(IntegrityError, match="preparation"), transaction.atomic():
        insert(actor=histotechnologist, kind="smear" if index else "liquid_based")
    replacement = cut_again(actor=histotechnologist, **args)
    assert replacement.replaces_id == original.pk and replacement.kind == kind
    assert replacement.number == 2 and replacement.part_id == part.pk and not replacement.block_id
    assert AuditEvent.objects.get(action="slide.cut_again").after["replaces"] == original.pk
    with pytest.raises(ValidationError, match="already"):
        cut_again(actor=histotechnologist, **args)
    assert Slide.objects.count() == 2


def test_hold_rejection_and_closure_apply_to_the_current_part(
    recorded_parts, screener, accessioner, histotechnologist, he, reason
):
    a, b = recorded_parts
    before = direct_args(screener, a, he, "smear")
    issue = raised(accessioner, a.case, reason, a)
    with pytest.raises(ValidationError) as stale:
        record_direct(**before)
    assert stale.value.code == "stale"
    # The existing hold stops grossing and blocks. A rejected part takes no work.
    original = record_direct(**direct_args(screener, a, he, "smear"))
    reject(histotechnologist, original)
    pending = direct_args(screener, a, he, "smear")
    decided(accessioner, issue, "reject", reviewed_material=True)
    assert not options(screener, a).direct_evidence
    with pytest.raises(ValidationError, match="rejected"):
        record_direct(**pending)
    with pytest.raises(ValidationError, match="rejected"):
        cut_again(
            actor=histotechnologist, case_id=a.case_id, slide_id=original.pk, first=2, stain=he
        )
    with pytest.raises(IntegrityError, match="active part"), transaction.atomic():
        insert_slide(a, screener, current_revision(he), number=2, kind="smear")
    pending = direct_args(screener, b, he, "liquid_based")
    cancel_case(actor=accessioner, case_id=b.case_id, reason="Example cancellation.")
    assert not preparation_options(screener, b.case_id)
    with pytest.raises(ValidationError) as closed:
        record_direct(**pending)
    assert closed.value.code == "closed"
    with pytest.raises(IntegrityError, match="open case"), transaction.atomic():
        insert_slide(b, screener, current_revision(he), kind="liquid_based")
    assert Slide.objects.get() == original


def test_reviewed_history_patient_and_audit_are_bound_to_the_slide(
    recorded_parts, screener, accessioner, he, female, supervisor, monkeypatch
):
    a, b = recorded_parts
    old = direct_args(screener, a, he, "smear")
    record_history(**form(accessioner, a.case), reason="New response.", biopsy="Example")
    with pytest.raises(ValidationError) as stale:
        record_direct(**old)
    assert stale.value.code == "stale"
    pending = direct_args(screener, b, he, "liquid_based")
    other = create_patient(actor=supervisor, sex=female, family_name="Example")
    move_case(actor=supervisor, case_id=b.case_id, to_patient=other.pk, reason="Correct case link.")
    with pytest.raises(ValidationError) as stale:
        record_direct(**pending)
    assert stale.value.code == "stale"

    record = microtomy.record_event

    def fail(**kwargs):
        record(**kwargs)
        raise RuntimeError("Audit failure.")

    monkeypatch.setattr(microtomy, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit failure"):
        record_direct(**direct_args(screener, b, he, "liquid_based"))
    assert not Slide.objects.exists() and not AuditEvent.objects.filter(action="slide.cut").exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("competing", ["slide", "history", "role", "close"])
def test_waiting_slide_rechecks_the_committed_case(
    recorded_parts, screener, accessioner, he, competing
):
    part = recorded_parts[0]
    save = partial(record_direct, **direct_args(screener, part, he, "smear"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if competing == "slide":
                save()
            elif competing == "role":
                screener.groups.clear()
            elif competing == "history":
                details = form(accessioner, part.case)
                details["preparations"][part.pk] = "liquid_based"
                record_history(**details, reason="Correct method.")
            else:
                cancel_case(actor=accessioner, case_id=part.case_id, reason="Case closed.")
            pid, waiting = submit(pool, save)
            wait_for_block(pid, backend_pid(), waiting)
        error = PermissionDenied if competing == "role" else ValidationError
        with pytest.raises(error) as refused:
            waiting.result(timeout=WAIT)
    if competing != "role":
        assert refused.value.code == ("closed" if competing == "close" else "stale")
    expected = int(competing == "slide")
    assert (
        Slide.objects.count() == AuditEvent.objects.filter(action="slide.cut").count() == expected
    )
    if competing == "history":
        assert options(screener, part).direct_kind == "liquid_based"
        with pytest.raises(IntegrityError, match="preparation"), transaction.atomic():
            insert_slide(part, screener, current_revision(he), kind="smear")
        assert record_direct(**direct_args(screener, part, he, "liquid_based")).number == 1


@pytest.mark.django_db(transaction=True)
def test_upgrade_keeps_prior_gynecologic_material_on_the_ordinary_route(
    accessioner, accession_args, histotechnologist, assistant, screener, he
):
    kind = CaseType.objects.create(
        code="LOCAL", name="Local type", kind=CaseKind.GYN_CYTOLOGY, prefix="Z"
    )
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([("cytology", "0003_screening")])
        legacy = accession_case(actor=accessioner, **accession_args(case_type=kind))
        part = legacy.parts.get()
        insert_slide(part, histotechnologist, current_revision(he), kind="touch")
        before = Slide.objects.values().get()
        MigrationExecutor(connection).migrate(heads)
        assert Slide.objects.values().get() == before
        assert not preparation_options(screener, legacy.pk)
        gross(assistant, part, ["Example"])
        (next_slide,) = prepare_from_part(
            actor=histotechnologist,
            case_id=legacy.pk,
            part_id=part.pk,
            first=2,
            count=1,
            kind="smear",
            stain=he,
        )
        assert next_slide.number == 2 and Block.objects.get().part_id == part.pk
        new = accession_case(actor=accessioner, **accession_args(case_type=kind))
        record_history(**form(accessioner, new))
        slide = record_direct(**direct_args(screener, new.parts.get(), he, "smear"))
        with pytest.raises(DatabaseError, match="Refusing to unapply histology.0009"):
            MigrationExecutor(connection).migrate([("histology", "0008_cytology_preparations")])
        assert Slide.objects.get(part__case=new) == slide
    finally:
        MigrationExecutor(connection).migrate(heads)
