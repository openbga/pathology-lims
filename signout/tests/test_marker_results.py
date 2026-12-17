"""Results on invented checked outputs, independent of diagnosis groupings."""

import json
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from cases.tests.issued import cancel_case, correct_part, move_case
from catalog.selectors import current_marker_choice, current_revision
from catalog.services import (
    create_marker_choice,
    create_stain,
    update_marker_choice,
    update_stain,
)
from core.models import AuditEvent
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from further_work import services as orders
from further_work.models import EventKind
from further_work.tests.test_domain import action, placement
from histology.checking import handoffs, mark_ready_again, send_back
from histology.microtomy import Cut, cut_slides, prepare_from_part
from histology.tests.test_staining_services import done, recut, reject, stain
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403
from signout import markers
from signout.marker_projection import project
from signout.marker_selectors import editor, outputs
from signout.marker_values import validate_frozen, validate_values
from signout.models import MarkerResultRevision
from signout.services import assign_case

pytestmark = pytest.mark.django_db


@pytest.fixture
def marker(supervisor):
    return create_stain(
        actor=supervisor,
        code="DEMO1",
        name="Example marker",
        kind="ihc",
        supplier="Private setup supplier",
        clone="Synthetic reference",
        protocol_note="Internal note only.",
    )


@pytest.fixture
def choice(supervisor):
    return create_marker_choice(actor=supervisor, code="R1", name="Example wording")


def more(case, slide, actor, marker, count=1):
    return cut_slides(
        actor=actor,
        case_id=case.pk,
        cuts=[Cut(slide.block_id, slide.number + 1, count)],
        kind="initial",
        stain=marker.pk,
    )


@pytest.fixture
def checked(slide_case, marker, histotechnologist):
    case, source = slide_case
    (slide,) = more(case, source, histotechnologist, marker)
    done(histotechnologist, case, slide)
    return case, slide


def claim(actor, case, slide=None, completion=None):
    key = {"slide_id": slide.pk} if slide is not None else {"completion_id": completion.pk}
    page = editor(actor, case.pk, **key)
    return dict(actor=actor, case_id=case.pk, token=page.token, **key)


def frozen(case, completion=None):
    """Python and SQL must agree on every byte of text and the chronology boundary."""
    key = completion.pk if completion else None
    result = project(case.pk, completion_id=key)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT signout_marker_projection(%s,%s)::text, signout_marker_recorded_at(%s,%s)",
            [case.pk, key, case.pk, key],
        )
        data, at = cursor.fetchone()
    assert json.loads(data) == result.markers
    assert at == result.recorded_at
    return result


def test_exact_entry_and_attribution(checked, signer, choice, marker, supervisor):
    case, slide = checked
    assert not frozen(case).markers and frozen(case).revision == 0
    signer.first_name, signer.last_name = "Example", "Recorder"
    signer.save()
    supplied = dict(
        narrative="Example\r\ntext",
        choice_revision_id=current_marker_choice(choice).pk,
        intensity="+000.00",
        intensity_unit="Symbol",
        proportion="-000000000001.010000",
        proportion_unit="units",
    )
    saved = markers.save_result(**claim(signer, case, slide), **supplied)
    assert saved.intensity_value == Decimal("0.00")
    assert saved.proportion_value == Decimal("-1.010000")
    assert saved.case_sequence == saved.number == 1 and saved.previous is None
    assert saved.patient_id == case.patient_id
    assert saved.assignment.pathologist_id == signer.pk
    assert saved.stain_revision_id == slide.stain_revision_id
    assert saved.completion_id is saved.target_id is None
    assert saved.recorded_by == signer and saved.recorder == "Example Recorder"
    expected = {
        "part": "A",
        "output": f"{case.number}-A1-2",
        "kind": "ihc",
        "code": marker.code,
        "name": marker.name,
        "revision": 1,
        "choice": {"code": choice.code, "name": choice.name, "revision": 1},
        "narrative": "Example\ntext",
        "intensity": supplied["intensity"],
        "intensity_unit": "Symbol",
        "proportion": supplied["proportion"],
        "proportion_unit": "units",
        "recorder": "Example Recorder",
        "recorded_at": saved.recorded_at.isoformat(timespec="microseconds"),
    }
    result = frozen(case)
    assert result.markers == [expected] and result.revision == 1
    assert result.recorded_at == saved.recorded_at
    event = AuditEvent.objects.get(action="marker.recorded")
    assert event.object_type == "signout.markerresultrevision" and event.object_id == str(saved.pk)
    assert event.actor == signer and event.after["narrative"] == saved.narrative
    assert "patient" not in event.after and "recorder" not in event.after
    signer.first_name = "Changed"
    signer.save()
    update_stain(
        actor=supervisor,
        stain_id=marker.pk,
        expected_revision=marker.revision,
        reason="Updated setup.",
        name="New example marker",
    )
    update_marker_choice(
        actor=supervisor,
        choice_id=choice.pk,
        expected_revision=choice.revision,
        reason="Updated list.",
        name="New example wording",
    )
    assert frozen(case) == result
    (row,) = outputs(supervisor, case.pk)
    assert not row.may_edit and row.current.recorder == expected["recorder"]
    assert row.current.choice == expected["choice"]
    assert row.stain.name == expected["name"]


def test_correction_retains_retired_choice_but_withdrawal_requires_new_entry(
    checked, signer, choice, supervisor
):
    case, slide = checked
    selected = current_marker_choice(choice)
    stale = claim(signer, case, slide)
    one = markers.save_result(**stale, choice_revision_id=selected.pk)
    assert frozen(case).markers[0]["choice"]["name"] == choice.name
    with pytest.raises(ValidationError) as refused:
        markers.save_result(**stale, narrative="Stale")
    assert refused.value.code == "changed"
    old = claim(signer, case, slide)
    update_marker_choice(
        actor=supervisor,
        choice_id=choice.pk,
        expected_revision=choice.revision,
        reason="Updated list.",
        is_active=False,
    )
    fields = claim(signer, case, slide)
    assert fields == old  # the retained choice is still offered
    with pytest.raises(ValidationError, match="unchanged"):
        markers.save_result(**fields, choice_revision_id=selected.pk, reason="No change")
    with pytest.raises(ValidationError) as refused:
        markers.save_result(**fields, narrative="Changed")
    assert "reason" in refused.value.message_dict
    two = markers.save_result(
        **fields, choice_revision_id=selected.pk, narrative="More text", reason="Second review"
    )
    assert two.previous == one and two.number == two.case_sequence == 2
    assert two.choice_revision_id == selected.pk
    first = frozen(case)
    assert first.markers[0]["choice"]["revision"] == 1 and first.revision == 2
    fields = claim(signer, case, slide)
    for invalid in ("", "\n ", "\x00", "z" * 1001, True):
        with pytest.raises(ValidationError):
            markers.withdraw_result(**fields, reason=invalid)
    three = markers.withdraw_result(**fields, reason="Entered on this output by mistake.")
    assert three.previous == two and three.withdrawn
    assert not three.narrative and three.choice_revision is None
    assert three.intensity_value is three.proportion_value is None
    after = frozen(case)
    assert after.revision == 3 and after.markers == [] and after.recorded_at == three.recorded_at
    page = editor(signer, case.pk, slide_id=slide.pk)
    assert page.row.current is None and not page.choices
    fields = claim(signer, case, slide)
    with pytest.raises(ValidationError):
        markers.withdraw_result(**fields, reason="Already withdrawn.")
    with pytest.raises(ValidationError):
        markers.save_result(**fields, narrative="No reason")
    with pytest.raises(ValidationError):
        markers.save_result(**fields, choice_revision_id=selected.pk, reason="Retired choice")
    four = markers.save_result(**fields, narrative="New entry", reason="Reviewed again")
    assert four.previous == three and four.number == 4
    (row,) = outputs(signer, case.pk)
    assert row.current.narrative == four.narrative and row.current.choice is None
    assert [entry.pk for entry in row.history] == [four.pk, three.pk, two.pk, one.pk]
    assert row.history[1].reason == three.reason
    assert AuditEvent.objects.get(action="marker.withdrawn").reason == three.reason


def test_current_draft_readers_and_assignment_after_role_loss(
    checked, signer, assistant, billing, pathologist, supervisor, clinic, make_user
):
    case, slide = checked
    initial = claim(signer, case, slide)
    with CaptureQueriesContext(connection) as queries:
        assert not outputs(billing, case.pk)
    assert all("signout_markerresultrevision" not in query["sql"] for query in queries)
    for denied in (make_user("admin-only", "admin"), supervisor, billing, pathologist):
        assert editor(denied, case.pk, slide_id=slide.pk) is None
        with pytest.raises(PermissionDenied):
            markers.save_result(**(initial | {"actor": denied}), narrative="No access")
    client = make_user("example-client", client=clinic)
    with pytest.raises(PermissionDenied):
        outputs(client, case.pk)
    with pytest.raises(PermissionDenied):
        markers.save_result(**(initial | {"actor": client}), narrative="No portal editing")
    first = markers.save_result(**initial, narrative="Example draft")
    for reader in (assistant, pathologist, supervisor):
        assert outputs(reader, case.pk)[0].current.narrative == first.narrative
    another = assign_case(
        actor=supervisor,
        case_id=case.pk,
        pathologist=pathologist.pk,
        seen=first.assignment_id,
        reason="Review reassigned.",
    )
    second = markers.save_result(
        **claim(pathologist, case, slide), narrative="Second review", reason="Corrected wording"
    )
    assert second.assignment == another and second.recorded_by == pathologist
    pending = claim(pathologist, case, slide)
    pathologist.groups.clear()
    with pytest.raises(PermissionDenied):
        markers.withdraw_result(**pending, reason="Role removed.")
    assert MarkerResultRevision.objects.count() == 2


def test_assignment_away_and_back_changed_part_and_other_case(
    checked, signer, supervisor, pathologist, drafted
):
    case, slide = checked
    old = claim(signer, case, slide)
    assert editor(signer, drafted.pk, slide_id=slide.pk) is None
    for attempt in (
        {"case_id": drafted.pk},
        {"slide_id": True},
        {"token": "X" * 64},
        {"token": "é" * 64},
        {"slide_id": 2**63},
        {"completion_id": 123},
    ):
        with pytest.raises(ValidationError):
            markers.save_result(**(old | attempt), narrative="Wrong output")
    for person in (pathologist, signer):
        assign_case(
            actor=supervisor,
            case_id=case.pk,
            pathologist=person.pk,
            seen=case.assignments.get(replaced_by=None).pk,
            reason="Reassigned.",
        )
    with pytest.raises(ValidationError):
        markers.save_result(**old, narrative="Stale assignment")
    recent = claim(signer, case, slide)
    correct_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=slide.part_id,
        reason="Updated source.",
        site_text="Synthetic source",
    )
    with pytest.raises(ValidationError):
        markers.save_result(**recent, narrative="Stale part")
    assert not MarkerResultRevision.objects.exists()


def test_moved_away_and_back_then_merged(checked, signer, supervisor, patient, other_patient):
    from cases.tests.test_patient_merges import merge

    case, slide = checked
    first = markers.save_result(**claim(signer, case, slide), narrative="First entry")
    assert first.patient_id == patient.pk
    pending = claim(signer, case, slide)
    for destination in (other_patient, patient):
        move_case(
            actor=supervisor,
            case_id=case.pk,
            to_patient=destination.pk,
            reason="Corrected example record.",
        )
        with pytest.raises(ValidationError) as refused:
            markers.withdraw_result(**pending, reason="Earlier review")
        assert refused.value.code == "changed"
    before_merge = claim(signer, case, slide)
    merge(supervisor, other_patient, patient)
    with pytest.raises(ValidationError):
        markers.withdraw_result(**before_merge, reason="Earlier identity")
    later = markers.save_result(
        **claim(signer, case, slide), narrative="Second entry", reason="New review"
    )
    assert later.patient_id == other_patient.pk and later.previous.patient_id == patient.pk
    assert not any(
        "patient" in after
        for after in AuditEvent.objects.filter(
            object_type="signout.markerresultrevision"
        ).values_list("after", flat=True)
    )


def test_cancellation_is_history_only(checked, signer, supervisor):
    case, slide = checked
    first = markers.save_result(**claim(signer, case, slide), narrative="Initial review")
    stale = claim(signer, case, slide)
    cancel_case(actor=supervisor, case_id=case.pk, reason="Duplicate order")
    with pytest.raises(ValidationError):
        markers.withdraw_result(**stale, reason="Case cancelled")
    assert not editor(signer, case.pk, slide_id=slide.pk)
    (row,) = outputs(signer, case.pk)
    assert row.current is None and row.history[0].pk == first.pk
    assert not row.may_edit and row.excluded == "Case cancelled."
    assert not frozen(case).markers


def test_sendback_and_open_hold_stay_independent(
    checked, supervisor, signer, histotechnologist, accessioner
):
    from catalog.services import create_reason
    from requisitions.status import holds
    from requisitions.tests.helpers import decided, raised

    case, slide = checked
    stale = claim(signer, case, slide)
    handoff = send_back(
        actor=signer, case_id=case.pk, reason="Review again.", seen_handoffs=handoffs(case.pk)
    )
    reason = create_reason(actor=supervisor, code="EX-HOLD", name="Example issue")
    issue = raised(accessioner, case, reason, slide.part)
    saved = markers.save_result(**claim(signer, case, slide), narrative="Example wording")
    assert holds(case.pk).get().pk == issue.pk
    assert case.send_backs.get().resolved_at is None
    decided(accessioner, issue)
    before_return = claim(signer, case, slide)
    mark_ready_again(actor=histotechnologist, case_id=case.pk, send_back_id=handoff.pk)
    for old in (stale, before_return):
        with pytest.raises(ValidationError):
            markers.withdraw_result(**old, reason="Old page")
    assert MarkerResultRevision.objects.get() == saved


def test_rejected_part_is_excluded_independently_of_diagnosis(
    assigned, parts, signer, histotechnologist, supervisor, marker, accessioner
):
    from catalog.services import create_reason
    from requisitions.tests.helpers import decided, raised

    case = assigned
    slides = []
    for part in parts:
        (slide,) = prepare_from_part(
            actor=histotechnologist,
            case_id=case.pk,
            part_id=part.pk,
            first=1,
            count=1,
            kind="smear",
            stain=marker.pk,
        )
        done(histotechnologist, case, slide)
        slides.append(slide)
    for slide in reversed(slides):
        markers.save_result(**claim(signer, case, slide), narrative="Example")
    assert [item["output"] for item in frozen(case).markers] == [
        f"{case.number}-A-1",
        f"{case.number}-B-1",
    ]
    stale = claim(signer, case, slides[0])
    reason = create_reason(actor=supervisor, code="MR-HOLD", name="Example issue")
    issue = raised(accessioner, case, reason, parts[0])
    decided(accessioner, issue, "reject", reviewed_material=True)
    with pytest.raises(ValidationError):
        markers.withdraw_result(**stale, reason="Old review")
    excluded, other = outputs(signer, case.pk)
    assert excluded.excluded == "Part rejected." and not excluded.may_edit
    assert excluded.history and not excluded.current
    assert other.current and other.may_edit
    assert [item["part"] for item in frozen(case).markers] == ["B"]


def test_unchecked_unrelated_and_repeated_markers(
    checked, slide_case, signer, histotechnologist, marker
):
    case, slide = checked
    _, routine = slide_case
    assert editor(signer, case.pk, slide_id=routine.pk) is None
    request = claim(signer, case, slide)
    (second,) = more(case, slide, histotechnologist, marker)
    assert editor(signer, case.pk, slide_id=second.pk) is None
    stain(histotechnologist, case, second)
    assert editor(signer, case.pk, slide_id=second.pk) is None
    from histology.tests.test_staining_services import check

    check(histotechnologist, case, second)
    with pytest.raises(ValidationError):
        markers.save_result(**request, narrative="Stale work")
    with pytest.raises(ValidationError):
        markers.save_result(
            **(claim(signer, case, slide) | {"slide_id": second.pk}), narrative="Wrong output"
        )
    markers.save_result(**claim(signer, case, second), narrative="Second")
    markers.save_result(**claim(signer, case, slide), narrative="First")
    assert [item["narrative"] for item in frozen(case).markers] == ["First", "Second"]
    assert [row.current.number for row in outputs(signer, case.pk)] == [1, 1]


def test_ordered_result_requires_live_completion_and_replacement_is_empty(
    checked, signer, histotechnologist, marker
):
    case, source = checked
    request = placement(
        case, source, signer, kind=marker.kind, revision_id=current_revision(marker).pk
    )
    order = orders.place(**request)
    ordinary = markers.save_result(**claim(signer, case, source), narrative="While order is open")
    slide = orders.produce(**action(histotechnologist, order, "produce")).slide
    done(histotechnologist, case, slide)
    completion = order.events.get(kind=EventKind.COMPLETED)
    assert editor(signer, case.pk, completion_id=completion.pk) is None
    saved = markers.save_result(**claim(signer, case, slide), narrative="Ordered output")
    assert saved.slide_id == slide.pk and saved.completion == completion
    assert not frozen(case, completion).markers
    stale = claim(signer, case, slide)
    reject(histotechnologist, case, slide)
    with pytest.raises(ValidationError):
        markers.withdraw_result(**stale, reason="After rejection")
    assert not editor(signer, case.pk, slide_id=slide.pk)
    old = outputs(signer, case.pk)[1]
    assert old.history[0].pk == saved.pk and old.excluded == "Slide rejected."
    replacement = recut(histotechnologist, case, slide, stain=marker.pk)
    assert not editor(signer, case.pk, slide_id=replacement.pk)
    done(histotechnologist, case, replacement)
    assert editor(signer, case.pk, slide_id=replacement.pk).row.history == ()
    result = frozen(case)
    assert result.revision == saved.case_sequence
    assert [row["output"] for row in result.markers] == [ordinary.output]
    fresh = markers.save_result(**claim(signer, case, replacement), narrative="New review")
    assert fresh.number == 1 and fresh.completion_id != completion.pk


def test_cancelled_output_does_not_become_an_ordinary_slide(
    slide_case, signer, histotechnologist, marker
):
    case, source = slide_case
    order = orders.place(
        **placement(case, source, signer, kind=marker.kind, revision_id=current_revision(marker).pk)
    )
    slide = orders.produce(**action(histotechnologist, order, "produce")).slide
    orders.cancel(**action(signer, order, "cancel"), reason="Stopped order")
    done(histotechnologist, case, slide)
    assert not editor(signer, case.pk, slide_id=slide.pk)
    (row,) = outputs(signer, case.pk)
    assert row.excluded == "Order cancelled." and not row.may_edit
    reject(histotechnologist, case, slide)
    replacement = recut(histotechnologist, case, slide, stain=marker.pk)
    done(histotechnologist, case, replacement)
    assert not editor(signer, case.pk, slide_id=replacement.pk)
    assert not frozen(case).markers


def test_audit_failure_rolls_back_and_caller_constraints_do_not_break_entry(
    checked, signer, monkeypatch
):
    case, slide = checked
    fields = claim(signer, case, slide)

    def fail(**_):
        raise RuntimeError("Synthetic failure.")

    with monkeypatch.context() as patch:
        patch.setattr(markers, "record_event", fail)
        with pytest.raises(RuntimeError, match="Synthetic failure"):
            markers.save_result(**fields, narrative="Not saved")
    assert not MarkerResultRevision.objects.exists()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        saved = markers.save_result(**fields, narrative="Saved")
    assert saved.number == saved.case_sequence == 1


def test_listing_and_projection_use_constant_query_counts(
    checked, marker, signer, histotechnologist, choice
):
    case, slide = checked
    selected = current_marker_choice(choice).pk

    def read(count):
        with CaptureQueriesContext(connection) as queries:
            rows = outputs(signer, case.pk)
            assert len(rows) == count and all(row.current.choice for row in rows)
        with CaptureQueriesContext(connection) as projection:
            assert len(project(case.pk).markers) == count
        assert len(projection) == 1
        return len(queries)

    markers.save_result(**claim(signer, case, slide), choice_revision_id=selected)
    one = read(1)
    slides = more(case, slide, histotechnologist, marker, 10)
    done(histotechnologist, case, *slides)
    for item in slides:
        markers.save_result(**claim(signer, case, item), choice_revision_id=selected)
    assert read(11) == one <= 7
    assert [row["output"] for row in frozen(case).markers] == sorted(
        row.output for row in outputs(signer, case.pk)
    )


def test_typed_exact_values_and_frozen_text_validation():
    value = validate_values(
        narrative=" Example\r\n text ",
        intensity="-999999999999.999999",
        intensity_unit=" µ ",
        proportion="+0000.000000",
    )
    assert value["intensity_unit"] == "µ" and value["proportion"] == "+0000.000000"
    value.pop("choice_revision_id")
    assert validate_frozen(has_choice=False, **value) == value
    for invalid in (
        {},
        {"narrative": "\t \n"},
        {"choice_revision_id": True},
        {"choice_revision_id": "1"},
        {"narrative": "x" * 4001},
        {"narrative": "bad\0text"},
        {"narrative": 1},
        {"narrative": "x", "intensity_unit": "units"},
        {"narrative": "x", "proportion_unit": "units"},
        {"narrative": "x", "proportion": "1", "proportion_unit": "x\ny"},
        {"narrative": "x", "intensity": "1", "intensity_unit": "u" * 41},
    ):
        with pytest.raises(ValidationError):
            validate_values(**invalid)
    for invalid in (
        "-.5",
        "1.",
        "1e3",
        "NaN",
        "-Infinity",
        "1.0000000",
        "１２",
        "1,0",
        "1_2",
        "1000000000000",
        0,
        True,
        Decimal("1"),
        None,
    ):
        with pytest.raises(ValidationError):
            validate_values(narrative="x", intensity=invalid)
        with pytest.raises(ValidationError):
            validate_frozen(has_choice=False, **(value | {"proportion": invalid}))


def test_history_access_stays_with_the_patient_seen_before_a_move(
    checked, signer, supervisor, other_patient, rf
):
    from core import access
    from core.concurrency import one_reading, reading_account
    from core.models import AccessCapacity, AccessKind, AccessRecord
    from signout.marker_selectors import note

    case, slide = checked
    request = rf.get("/")
    request.user = signer
    with one_reading():
        reader = reading_account(request)
        assert editor(reader, case.pk, slide_id=slide.pk)
        note(request, reader, case.pk)
    move_case(
        actor=supervisor, case_id=case.pk, to_patient=other_patient.pk, reason="Corrected link."
    )
    access.write(request)
    read = AccessRecord.objects.get(account=signer, kind=AccessKind.HISTORY)
    assert read.object_type == "cases.case" and read.object_id == str(case.pk)
    assert read.patient_at_read_id == case.patient_id
    assert read.capacity == AccessCapacity.LABORATORY


def test_rejecting_the_order_source_excludes_its_completed_output(
    slide_case, signer, histotechnologist, marker
):
    case, source = slide_case
    order = orders.place(
        **placement(
            case,
            source,
            signer,
            source=f"slide:{source.pk}",
            kind=marker.kind,
            revision_id=current_revision(marker).pk,
        )
    )
    slide = orders.produce(**action(histotechnologist, order, "produce")).slide
    done(histotechnologist, case, slide)
    saved = markers.save_result(**claim(signer, case, slide), narrative="Initial entry")
    assert frozen(case).markers
    reject(histotechnologist, case, source, to_cut_again=False)
    assert not editor(signer, case.pk, slide_id=slide.pk)
    (row,) = outputs(signer, case.pk)
    assert row.excluded == "Source slide rejected." and row.history[0].pk == saved.pk
    assert not frozen(case).markers


def test_ordinary_result_editor_closes_at_sign_out(checked, signer, synthetic_pdf):
    from reports.tests.conftest import sign

    case, slide = checked
    fields = claim(signer, case, slide)
    sign(signer, case)
    assert editor(signer, case.pk, slide_id=slide.pk) is None
    with pytest.raises(ValidationError):
        markers.save_result(**fields, narrative="Too late.")
    assert not MarkerResultRevision.objects.exists()
