"""Order one synthetic roster; each position remains an ordinary, independent request."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from access_review.tests.conftest import reader as reader
from access_review.tests.conftest import review_grant as review_grant
from access_review.tests.test_merges import entries, event_key
from cases import corrections
from cases.status import status_of
from cases.tests.issued import cancel_case, correct_part
from catalog import services as catalog
from catalog.selectors import current_marker_panel, current_revision
from core import access
from core.models import AccessKind, AuditEvent
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from further_work import history, links, queues, selectors, services
from further_work.models import Event, Kind, Order, PanelOrder
from further_work.status import FURTHER_WORK, outstanding, work_count
from histology.microtomy import prepare_from_part
from histology.models import Slide
from histology.status import READY_FOR_REVIEW
from histology.tests.test_staining_services import done, reject
from reports.models import ReportVersion
from reports.stage import SIGNED_OUT
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import *  # noqa: F403 - the assigned slide case
from reports.tests.conftest import sign
from reports.tests.further_addenda import issue
from reports.tests.test_concurrency import reassigning
from reports.tests.test_database import insert_version
from signout import diagnosis

from .test_domain import action, placement, return_to_review

pytestmark = pytest.mark.django_db


def new_marker(supervisor, code, kind):
    stain = catalog.create_stain(
        actor=supervisor, code=code, name=f"Example {code}", kind=kind, clone=f"Example {code}"
    )
    return current_revision(stain)


def new_panel(supervisor, code, revisions):
    panel = catalog.create_marker_panel(
        actor=supervisor,
        code=code,
        name=f"Example {code}",
        member_revision_ids=[row.pk for row in revisions],
    )
    return current_marker_panel(panel)


@pytest.fixture
def panel(supervisor):
    first = new_marker(supervisor, "ALPHA", Kind.IHC)
    second = new_marker(supervisor, "BETA", Kind.ISH)
    return new_panel(supervisor, "GROUP", [second, first])


def requested(case, slide, actor, panel, **changes):
    options = selectors.options(actor, case.pk)
    chosen = next(row for row in options.panels if row.pk == panel.pk)
    return {
        "actor": actor,
        "case_id": case.pk,
        "token": chosen.token,
        "panel_revision_id": chosen.pk,
        "source": f"block:{slide.block_id}",
        "reason": "Additional work requested together.",
    } | changes


def revise(supervisor, panel, **changes):
    parent = catalog.update_marker_panel(
        actor=supervisor,
        panel_id=panel.panel_id,
        expected_revision=panel.sequence,
        reason="Revise the example list.",
        **changes,
    )
    return current_marker_panel(parent)


def marker_change(supervisor, stain, **changes):
    return catalog.update_stain(
        actor=supervisor,
        stain_id=stain.pk,
        expected_revision=stain.revision,
        reason="Review this example marker.",
        **changes,
    )


def audits():
    return AuditEvent.objects.filter(action="further_work.ordered")


def test_handoff_invalidates_panel_review_but_keeps_exact_retry(
    slide_case, signer, histotechnologist, panel
):
    case, source = slide_case
    stale = requested(case, source, signer, panel)
    return_to_review(case, signer, histotechnologist)
    with pytest.raises(ValidationError) as refusal:
        services.place_panel(**stale)
    assert refusal.value.code == "changed"
    assert not PanelOrder.objects.exists() and not Order.objects.exists() and not audits().exists()

    fields = requested(case, source, signer, panel)
    orders = services.place_panel(**fields)
    for order in orders:
        services.cancel(**action(signer, order, "cancel"), reason="Withdraw this request.")
    stale = requested(case, source, signer, panel)
    return_to_review(case, signer, histotechnologist)
    with pytest.raises(ValidationError) as refusal:
        services.place_panel(**stale)
    assert refusal.value.code == "changed"
    assert services.place_panel(**fields) == orders
    assert PanelOrder.objects.count() == 1
    assert audits().count() == Order.objects.count() == len(orders)


def test_order_and_individual_queues_replacement_and_sign_guard(
    slide_case, panel, signer, histotechnologist
):
    case, source = slide_case
    single = placement(case, source, signer)
    request = requested(case, source, signer, panel)
    first, second = services.place_panel(**request)
    assert (first.sequence, second.sequence) == (1, 2)
    assert (first.kind, second.kind) == (Kind.ISH, Kind.IHC)
    assert [first.stain_revision_id, second.stain_revision_id] == list(
        panel.members.values_list("stain_revision_id", flat=True)
    )
    batch = PanelOrder.objects.get()
    assert batch.panel_revision == panel and batch.part_id == source.part_id
    assert batch.procedure_id == source.part.procedure_id and batch.part_revision == 1
    assert batch.procedure_name == source.part.procedure.name
    assert len({batch.submission_id, first.submission_id, second.submission_id}) == 3
    assert (first.panel_position, second.panel_position) == (1, 2)
    for member in first, second:
        assert member.panel_order_id == batch.pk and member.ordered_by == signer
        assert member.assignment.pathologist == signer and member.target is None
        assert member.slide is None and member.block_id == source.block_id
        assert member.checksum == member.stain_revision.data_sha256
        audit = audits().get(object_id=str(member.pk))
        assert audit.actor == signer and audit.reason == request["reason"]
        assert audit.after["panel_order"] == batch.pk
        assert audit.after["panel_revision"] == panel.pk
        assert audit.after["panel_position"] == member.panel_position
        assert audit.after["procedure"] == batch.procedure_id
        assert "patient" not in audit.after
    assert work_count(case.pk) == 2 and status_of(signer, case) == FURTHER_WORK
    assert set(queues.bench_orders(histotechnologist)) == {first, second}
    assert queues.my_waiting(signer).get() == first
    assert not queues.awaiting_addendum(signer).exists()
    assert list(Slide.objects.all()) == [source]
    assert not Event.objects.exists()
    with pytest.raises(ValidationError):
        services.place(**single)
    second_row, first_row = selectors.history(histotechnologist, case.pk)
    assert first_row.panel is second_row.panel
    assert first_row.panel_position == 1 and second_row.panel_position == 2
    assert first_row.panel.code == panel.code and first_row.panel.name == panel.name
    assert first_row.panel.sequence == 1 and first_row.panel.designator == "A"
    assert [row.pk for row in first_row.panel.orders] == [first.pk, second.pk]
    assert [row.number for row in first_row.panel.orders] == [first_row.number, second_row.number]
    assert selectors.detail(signer, case.pk, second.pk).panel == first_row.panel
    services.cancel(**action(signer, first, "cancel"), reason="Withdraw just the first order.")
    assert queues.my_waiting(signer).get() == second
    with pytest.raises(IntegrityError, match="outstanding further work"), transaction.atomic():
        insert_version(case, signer, at=timezone.now())
    replacement = services.place(**placement(case, source, signer, replaces_id=first.pk))
    assert replacement.panel_order is None and replacement.panel_position is None
    assert replacement.replaces_id == first.pk and replacement.sequence == 3
    services.cancel(**action(signer, replacement, "cancel"), reason="Withdraw replacement.")
    output = services.produce(**action(histotechnologist, second, "produce"))
    assert output.slide.stain_revision_id == second.stain_revision_id
    done(histotechnologist, case, output.slide)
    assert not outstanding().exists() and status_of(signer, case) == READY_FOR_REVIEW
    assert selectors.detail(signer, case.pk, first.pk).panel == first_row.panel


def test_panel_token_is_not_a_single_or_another_roster_and_retry_is_exact(
    slide_case, signer, panel, supervisor
):
    case, slide = slide_case
    second = new_panel(supervisor, "OTHER", [panel.members.first().stain_revision])
    request = requested(case, slide, signer, panel)
    single = placement(case, slide, signer)
    with pytest.raises(ValidationError):
        services.place(**(single | {"token": request["token"]}))
    for changes in (
        {"token": single["token"]},
        {"panel_revision_id": second.pk},
        {"panel_revision_id": True},
        {"panel_revision_id": None},
        {"source": "slide:0"},
        {"reason": "   "},
        {"reason": "x" * 1001},
        {"target_id": True},
        {"target_id": 1},
    ):
        with pytest.raises(ValidationError):
            services.place_panel(**(request | changes))
    assert not PanelOrder.objects.exists()
    saved = services.place_panel(**request)
    revise(supervisor, panel, is_active=False)
    assert services.place_panel(**request) == saved
    for changes in (
        {"source": f"slide:{slide.pk}"},
        {"reason": "Different reason."},
        {"panel_revision_id": second.pk},
        {"target_id": 9},
    ):
        with pytest.raises(ValidationError):
            services.place_panel(**(request | changes))
    assert audits().count() == Order.objects.count() == 2


def test_grouped_history_keeps_the_original_attribution_across_a_move(
    rf, reader, supervisor, signer, panel, slide_case, other_patient
):
    case, source = slide_case
    orders = services.place_panel(**requested(case, source, signer, panel))
    stale = requested(case, source, signer, panel)
    request = rf.get("/")
    request.user = signer
    selectors.note(request, signer, case.pk)
    (note,) = access.noted(request)
    assert note.kind == AccessKind.HISTORY and note.patient_at_read_id == case.patient_id
    move(supervisor, case.pk, other_patient)
    access.write(request)
    with pytest.raises(ValidationError):
        services.place_panel(**stale)
    current = selectors.history(signer, case.pk)
    assert current[0].panel == current[1].panel
    expected = {event_key("further_work.ordered", order) for order in orders}
    expected.add(("read", str(note.pk)))
    earlier = entries(reader, patient=case.patient_id)
    assert expected.isdisjoint(entries(reader, patient=other_patient.pk))
    for key in expected:
        assert earlier[key]["case_id"] == case.pk and not earlier[key]["inferred"]
        assert orders[0].reason not in str(earlier[key])


def test_assignment_denial_and_loss_of_permission(
    slide_case, signer, panel, pathologist, supervisor, clinic, make_user
):
    case, slide = slide_case
    request = requested(case, slide, signer, panel)
    portal = make_user("example-client", client=clinic)
    for denied in (supervisor, make_user("example-admin", "admin"), pathologist):
        assert selectors.options(denied, case.pk) is None
        with pytest.raises((PermissionDenied, ValidationError)):
            services.place_panel(**(request | {"actor": denied}))
    with pytest.raises(PermissionDenied):
        services.place_panel(**(request | {"actor": portal}))
    reassigning(supervisor, case, pathologist)()
    with pytest.raises(PermissionDenied):
        services.place_panel(**request)
    reassigning(supervisor, case, signer)()
    with pytest.raises(ValidationError):
        services.place_panel(**request)
    assert not Order.objects.exists() and not PanelOrder.objects.exists()
    signer.user_permissions.clear()
    fields = requested(case, slide, signer, panel)
    first, _ = services.place_panel(**fields)
    with pytest.raises(PermissionDenied):
        selectors.detail(portal, case.pk, first.pk)
    signer.groups.clear()
    with pytest.raises(PermissionDenied):
        services.place_panel(**fields)
    assert audits().count() == 2


def test_procedure_and_part_corrections_require_fresh_review_and_keep_prior_details(
    slide_case, signer, supervisor, panel, punch, excision
):
    case, slide = slide_case
    request = requested(case, slide, signer, panel)
    changed = catalog.update_procedure(
        actor=supervisor,
        procedure_id=punch.pk,
        expected_revision=punch.revision,
        name="Renamed example",
        reason="Clarify the example.",
    )
    with pytest.raises(ValidationError):
        services.place_panel(**request)
    args = dict(
        actor=supervisor, case_id=case.pk, part_id=slide.part_id, reason="Correct the example."
    )
    request = requested(case, slide, signer, panel)
    correct_part(**args, procedure=excision)
    with pytest.raises(ValidationError):
        services.place_panel(**request)
    correct_part(**args, procedure=changed)
    with pytest.raises(ValidationError):
        services.place_panel(**request)
    request = requested(case, slide, signer, panel)
    correction = correct_part(**args, site_text="Revised synthetic location")
    with pytest.raises(ValidationError):
        services.place_panel(**request)
    assert not PanelOrder.objects.exists()
    selected = selectors.options(signer, case.pk).sources[0]
    assert selected.procedure_id == changed.pk and selected.procedure_revision == changed.revision
    assert selected.part_revision == correction.part.revision
    first, _ = services.place_panel(**requested(case, slide, signer, panel))
    correct_part(**args, procedure=excision)
    row = selectors.detail(signer, case.pk, first.pk)
    assert row.panel.procedure_name == changed.name and row.panel.procedure_code == changed.code
    assert row.panel.part_revision == selected.part_revision
    assert row.panel.procedure_id == changed.pk and row.panel.procedure_revision == changed.revision


def test_changed_retired_and_reactivated_members_and_panels_need_review(
    slide_case, signer, panel, supervisor
):
    case, source = slide_case
    request = requested(case, source, signer, panel)
    member = panel.members.first().stain_revision
    retired = marker_change(supervisor, member.stain, is_active=False)
    assert not selectors.options(signer, case.pk).panels
    restored = marker_change(supervisor, retired, is_active=True)
    assert current_revision(restored) == member and not selectors.options(signer, case.pk).panels
    with pytest.raises(ValidationError):
        services.place_panel(**request)
    ids = list(panel.members.values_list("stain_revision_id", flat=True))
    second = revise(supervisor, panel, member_revision_ids=ids, expected_retirements=[1, 0])
    with pytest.raises(ValidationError):
        services.place_panel(**request)
    stale = requested(case, source, signer, second)
    retired_panel = revise(supervisor, second, is_active=False)
    assert not selectors.options(signer, case.pk).panels
    reviewed = revise(supervisor, retired_panel, is_active=True)
    with pytest.raises(ValidationError):
        services.place_panel(**stale)
    stale = requested(case, source, signer, reviewed)
    revised = marker_change(supervisor, restored, clone="Revised synthetic label")
    assert not selectors.options(signer, case.pk).panels
    with pytest.raises(ValidationError):
        services.place_panel(**stale)
    ids[0] = current_revision(revised).pk
    final = revise(supervisor, reviewed, member_revision_ids=ids[::-1])
    with pytest.raises(ValidationError):
        services.place_panel(**(stale | {"panel_revision_id": final.pk}))
    orders = services.place_panel(**requested(case, source, signer, final))
    assert [row.stain_revision_id for row in orders] == ids[::-1]
    assert selectors.history(signer, case.pk)[0].stain.clone == revised.clone


def test_direct_slide_outputs_use_frozen_revisions_and_rejected_sources_stop_new_work(
    slide_case, signer, panel, histotechnologist, supervisor
):
    case, source = slide_case
    user = histotechnologist
    (direct,) = prepare_from_part(
        actor=user,
        case_id=case.pk,
        part_id=source.part_id,
        first=1,
        count=1,
        kind="smear",
        stain=source.stain_revision.stain_id,
    )
    done(user, case, direct)
    request = requested(case, source, signer, panel, source=f"slide:{direct.pk}")
    orders = services.place_panel(**request)
    stale = requested(case, source, signer, panel, source=f"slide:{source.pk}")
    reject(user, case, source, to_cut_again=False)
    with pytest.raises(ValidationError):
        services.place_panel(**stale)
    marker_change(supervisor, orders[0].stain_revision.stain, is_active=False)
    outputs = []
    for order in orders:
        assert order.slide_id == direct.pk and order.block_id is None
        event = services.produce(**action(user, order, "produce"))
        assert event.slide.kind == direct.kind and event.slide.block_id is None
        assert event.slide.stain_revision_id == order.stain_revision_id
        outputs.append(event.slide)
    assert outputs[0] != outputs[1]
    done(user, case, *outputs)
    assert not outstanding().exists()
    assert services.place_panel(**request) == orders
    cancel_case(actor=supervisor, case_id=case.pk, reason="Duplicate example.")
    assert all(row.panel and not row.tokens for row in selectors.history(user, case.pk))
    with pytest.raises(ValidationError):
        services.place_panel(**request)


def test_each_signed_panel_member_has_its_own_followup_and_unreplaced_target(
    slide_case, panel, signer, viewer_signer, histotechnologist, synthetic_pdf
):
    case, source = slide_case
    unsigned = requested(case, source, signer, panel)
    target = sign(signer, case)
    with pytest.raises(ValidationError):
        services.place_panel(**(unsigned | {"target_id": target.pk}))
    stale = requested(case, source, signer, panel, target_id=target.pk)
    with pytest.raises(ValidationError):
        services.place_panel(**(stale | {"target_id": None}))
    replacement = amendment(viewer_signer, case, target)
    for choice in target, replacement:
        with pytest.raises(ValidationError):
            services.place_panel(**(stale | {"target_id": choice.pk}))
    before = list(Slide.objects.values())
    fields = requested(case, source, viewer_signer, panel, target_id=replacement.pk)
    first, second = services.place_panel(**fields)
    assert first.assignment_id is None and second.target_id == first.target_id == replacement.pk
    assert status_of(signer, case) == SIGNED_OUT
    assert set(queues.bench_orders(histotechnologist)) == {first, second}
    assert queues.my_waiting(viewer_signer).count() == 1 and not queues.my_waiting(signer).exists()
    viewer_signer.user_permissions.clear()
    with pytest.raises(PermissionDenied):
        services.place_panel(**fields)
    completions = []
    for member in first, second:
        for step in "produce", "stain", "check":
            event = getattr(services, step)(**action(histotechnologist, member, step))
        assert event.slide_id is None
        completions.append(event.pk)
    assert set(queues.awaiting_addendum(signer)) == {first, second}
    first_issue = issue(signer, case, replacement, completions[0])
    assert queues.awaiting_addendum(signer).get() == second
    second_issue = issue(signer, case, replacement, completions[1])
    assert links.issued_orders(signer, case.pk) == {
        first_issue.pk: first.pk,
        second_issue.pk: second.pk,
    }
    assert not queues.awaiting_addendum(signer).exists()
    assert list(Slide.objects.values()) == before


def test_future_target_rolls_back_batch_and_audit(
    slide_case, panel, signer, synthetic_pdf, monkeypatch
):
    case, source = slide_case
    draft = case.diagnoses.get()
    ahead = timezone.now() + timedelta(minutes=10)
    with monkeypatch.context() as patch:
        patch.setattr(diagnosis, "_database_clock", lambda: ahead)
        diagnosis.save_diagnosis(
            actor=signer,
            case_id=case.pk,
            diagnosis_id=draft.pk,
            expected_revision=draft.revision,
            parts=[source.part_id],
            text="Revised synthetic example.",
        )
    target = sign(signer, case)
    assert ReportVersion.objects.get().signed_at == ahead
    with pytest.raises(ValidationError) as refusal:
        services.place_panel(**requested(case, source, signer, panel, target_id=target.pk))
    assert refusal.value.code == "time_order"
    assert not Order.objects.exists() and not PanelOrder.objects.exists() and not audits().exists()


def test_panel_cannot_predate_the_part_revision_it_records(
    slide_case, signer, panel, supervisor, monkeypatch
):
    case, source = slide_case
    ahead = timezone.now() + timedelta(minutes=10)
    monkeypatch.setattr(corrections, "_next_in_history", lambda case_id: (ahead, 1))
    correct_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=source.part_id,
        site_text="Revised synthetic location",
        reason="Correct the example.",
    )
    with pytest.raises(ValidationError) as refusal:
        services.place_panel(**requested(case, source, signer, panel))
    assert refusal.value.code == "time_order"
    assert not Order.objects.exists() and not PanelOrder.objects.exists() and not audits().exists()


def test_later_audit_failure_rolls_back_the_entire_batch(slide_case, signer, panel, monkeypatch):
    case, source = slide_case
    request = requested(case, source, signer, panel)
    record = history.record_event

    def fail_second(**fields):
        if fields["after"]["panel_position"] == 2:
            assert audits().count() == 1
            raise RuntimeError("Audit unavailable.")
        return record(**fields)

    with monkeypatch.context() as patch:
        patch.setattr(history, "record_event", fail_second)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            services.place_panel(**request)
    assert not Order.objects.exists() and not PanelOrder.objects.exists() and not audits().exists()
    assert status_of(signer, case) == READY_FOR_REVIEW
    assert len(services.place_panel(**request)) == 2


def test_options_history_and_single_detail_queries_are_bounded(
    slide_case, signer, panel, supervisor
):
    case, source = slide_case

    def counts(total, requested_pk):
        with CaptureQueriesContext(connection) as options:
            assert len(selectors.options(signer, case.pk).panels) == total
        with CaptureQueriesContext(connection) as rows:
            assert len(selectors.history(signer, case.pk)) == 2 * total
        with CaptureQueriesContext(connection) as detail:
            assert len(selectors.detail(signer, case.pk, requested_pk).panel.orders) == 2
        return len(options), len(rows), len(detail)

    first, _ = services.place_panel(**requested(case, source, signer, panel))
    one = counts(1, first.pk)
    revisions = [member.stain_revision for member in panel.members.all()]
    for i in range(1, 5):
        another = new_panel(supervisor, f"G{i}", revisions)
        services.place_panel(**requested(case, source, signer, another))
    assert counts(5, first.pk) == one
