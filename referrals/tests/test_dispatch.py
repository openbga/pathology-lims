"""Only synthetic case identifiers, with no patient information on the review surface."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from cases.days import laboratory_date
from cases.models import Case
from cases.tests import issued
from core import access
from core.models import AuditEvent
from custody.models import Action, CustodyEvent
from custody.tests.helpers import edit, location, move
from emergency.tests.test_case_moves_and_cancellations import move as move_patient
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from further_work import services as orders
from further_work.tests.test_domain import action, placement
from histology.services import withdraw_block
from histology.tests.test_staining_services import reject
from patients.services import update_patient
from processing.tests import helpers as processing
from referrals import directory, dispatch, returns
from referrals import dispatch_selectors as read
from referrals.models import Dispatch, DispatchRevision, ReturnAttempt
from reports.tests.conftest import sign
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from stain_runs.tests import helpers as staining
from stain_runs.tests.conftest import *  # noqa: F403

pytestmark = pytest.mark.django_db


@pytest.fixture
def outside(supervisor):
    place = location(supervisor, "EXT", "external")
    lab = directory.create_laboratory(
        actor=supervisor,
        code="OUT",
        name="Synthetic outside laboratory",
        address="Example plaza, Example region, Exampleland",
        location_revision_id=place.revisions.get().pk,
    )
    return lab.revisions.get()


@pytest.fixture
def inside(supervisor):
    return location(supervisor, "STORE", "storage").revisions.get()


def sending(user, case, outside, *items):
    page = read.options(user, case.pk)
    return dict(
        actor=user,
        case_id=case.pk,
        token=page.token,
        laboratory_revision_id=outside.pk,
        items=[f"{item._meta.model_name}:{item.pk}" for item in items],
        test="  Synthetic study — A / 02  ",
        sent_on=laboratory_date(timezone.now()),
        carrier="Example courier",
        tracking_number="000044XY",
    )


def scanning(user, request, inside, *, position=0):
    page = read.detail(user, request.case_id, request.pk)
    line = page.lines[position]
    return dict(
        actor=user,
        case_id=request.case_id,
        dispatch_id=request.pk,
        line_id=line.pk,
        token=line.return_token,
        location_revision_id=inside.pk,
        identifier=line.identifier,
    )


def decision(user, request, action):
    page = read.detail(user, request.case_id, request.pk)
    return dict(
        actor=user,
        case_id=request.case_id,
        dispatch_id=request.pk,
        token=getattr(page, f"{action}_token"),
        reason="Synthetic correction.",
    )


def immediate():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")


def test_exact_roster_partial_returns_and_audit(
    case, material, outside, inside, histotechnologist, supervisor, billing, caplog
):
    args = sending(
        histotechnologist, case, outside, material.block, material.direct, material.slide
    )
    request = dispatch.send(**args)
    assert dispatch.send(**args) == request
    immediate()
    initial = DispatchRevision.objects.get(dispatch=request)
    assert initial.test == args["test"] and initial.tracking_number == "000044XY"
    assert initial.actor == histotechnologist and initial.patient_id == case.patient_id
    assert (
        request.laboratory_revision == outside and request.sequence == 1 and not initial.target_id
    )
    assert request.item_count == request.lines.count() == 3
    for line in request.lines.all():
        assert (
            line.sent.action == Action.SENT and line.sent.destination == outside.location_revision
        )
        assert (
            line.sent.actor == line.sent.handler == line.sent.relinquished_by == histotechnologist
        )
        assert line.sent.previous_id is None and line.sent.received_by_id is None
    page = read.detail(supervisor, case.pk, request.pk)
    assert page.row == read.case_panel(billing, case).rows[0]
    assert page.row.number == f"{case.number}-SEND-1" and page.row.reportable
    assert {line.identifier for line in page.lines} == {
        f"{case.number}-A1",
        f"{case.number}-A-1",
        f"{case.number}-A1-1",
    }
    for i in range(3):
        scan = scanning(supervisor, request, inside, position=i)
        stale = scanning(supervisor, request, inside, position=i)
        result = returns.scan(**scan)
        assert result.outcome == "matched" and result.line.sent_id == result.returned.previous_id
        assert result.returned.destination == inside
        assert result.actor == result.returned.actor == result.returned.received_by == supervisor
        assert result.returned.relinquished_by is None and result.patient_id == case.patient_id
        assert returns.scan(**scan) == result
        with pytest.raises(ValidationError):
            returns.scan(**stale)
        assert read.case_panel(supervisor, case).rows[0].out_count == 2 - i
        immediate()
    assert read.reportable().get() == request and not read.outstanding().exists()
    assert Dispatch.objects.count() == 1 and ReturnAttempt.objects.count() == 3
    assert CustodyEvent.objects.count() == 6
    audit = list(
        AuditEvent.objects.filter(
            object_type__in=("referrals.dispatchrevision", "referrals.returnattempt")
        ).values()
    )
    assert len(audit) == 4
    for value in (
        args["test"].strip(),
        args["carrier"],
        args["tracking_number"],
        scan["identifier"],
    ):
        assert value not in str(audit) + caplog.text


def correction(user, request, **changes):
    latest = read.detail(user, request.case_id, request.pk).current
    return (
        decision(user, request, "correct")
        | {key: getattr(latest, key) for key in dispatch.DETAILS}
        | changes
    )


def test_read_scope_and_roles(
    case,
    material,
    outside,
    inside,
    clinic,
    make_user,
    supervisor,
    histotechnologist,
    billing,
    accessioner,
    another_case,
):
    allowed = sending(histotechnologist, case, outside, material.direct)
    portal = make_user("portal", client=clinic)
    for user in (portal, make_user("norole"), billing, accessioner):
        with CaptureQueriesContext(connection) as reads:
            with pytest.raises(PermissionDenied):
                read.options(user, case.pk)
            with pytest.raises(PermissionDenied):
                dispatch.send(**(allowed | {"actor": user}))
        assert not any("patients_patient" in q["sql"] for q in reads)
    request = dispatch.send(**allowed)
    for call in (
        lambda: read.detail(portal, case.pk, request.pk),
        lambda: read.case_panel(portal, case),
    ):
        with pytest.raises(PermissionDenied):
            call()
    with pytest.raises(Dispatch.DoesNotExist):
        read.detail(supervisor, another_case.pk, request.pk)
    for user in (billing, accessioner):
        panel = read.case_panel(user, case)
        detail = read.detail(user, case.pk, request.pk)
        assert len(panel.rows) == 1 and not panel.can_send and not detail.can_change
        assert not any(
            (
                detail.correct_token,
                detail.cancel_token,
                detail.void_token,
                detail.lines[0].return_token,
                detail.locations,
            )
        )
    args = scanning(histotechnologist, request, inside)
    void = decision(histotechnologist, request, "void")
    histotechnologist.groups.clear()
    for call, fields in ((dispatch.send, allowed), (returns.scan, args), (dispatch.void, void)):
        with pytest.raises(PermissionDenied):
            call(**fields)
    with pytest.raises(PermissionDenied):
        read.detail(histotechnologist, case.pk, request.pk)
    assert returns.scan(**scanning(supervisor, request, inside)).outcome == "matched"


def test_patient_revision_and_move(
    case, material, patient, other_patient, supervisor, plain_assistant, inside, outside
):
    stale = sending(plain_assistant, case, outside, material.block)
    update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        family_name="SyntheticUpdated",
        reason="Example change.",
    )
    with pytest.raises(ValidationError):
        dispatch.send(**stale)
    args = sending(plain_assistant, case, outside, material.direct)
    with CaptureQueriesContext(connection) as allowed:
        request = dispatch.send(**args)
    locks = [q["sql"] for q in allowed if 'FROM "patients_patient"' in q["sql"]]
    assert len(locks) == 1 and 'SELECT "id"' in locks[0] and "FOR SHARE" in locks[0]
    before = read.detail(plain_assistant, case.pk, request.pk)
    scan = scanning(plain_assistant, request, inside)
    correction_args = correction(plain_assistant, request, test="Synthetic update")
    old_request = RequestFactory().get("/")
    old_request.user = plain_assistant
    read.note(old_request, plain_assistant, case.pk)
    move_patient(supervisor, case.pk, other_patient)
    for operation, submitted in (
        (dispatch.send, args),
        (returns.scan, scan),
        (dispatch.correct, correction_args),
    ):
        with pytest.raises(ValidationError):
            operation(**submitted)
    corrected = dispatch.correct(**correction(plain_assistant, request, test="Synthetic update"))
    returned = returns.scan(**scanning(plain_assistant, request, inside))
    initial = request.revisions.get(sequence=1)
    assert initial.patient_id == access.noted(old_request)[0].patient_at_read_id == patient.pk
    assert corrected.patient_id == returned.patient_id == other_patient.pk
    after = read.detail(plain_assistant, case.pk, request.pk)
    for value in (
        patient.family_name,
        patient.given_names,
        str(patient.birth_date),
        other_patient.family_name,
        "SyntheticUpdated",
        other_patient.given_names,
    ):
        assert value not in str((before, after, args["token"]))
    immediate()


def test_roster_validation_and_retry(case, material, another_case, roster, outside, supervisor):
    args = sending(supervisor, case, outside, material.block)
    for items in (
        [],
        ["part:1"],
        args["items"] * 2,
        [True],
        "block:1",
        [f"slide:{roster[-1].pk}", *args["items"]],
        [f"block:0{material.block.pk}"],
    ):
        with pytest.raises(ValidationError):
            dispatch.send(**(args | {"items": items}))
    for change in (
        {"token": args["token"] + "x"},
        {"case_id": another_case.pk},
        {"laboratory_revision_id": True},
        {"test": " "},
        {"test": "\x00"},
        {"test": "x" * 1001},
        {"carrier": 55},
        {"tracking_number": " "},
        {"tracking_number": 123},
        {"sent_on": timezone.now()},
        {"sent_on": laboratory_date(case.received_at) - timedelta(days=1)},
        {"sent_on": args["sent_on"] + timedelta(days=1)},
    ):
        with pytest.raises(ValidationError):
            dispatch.send(**(args | change))
    assert not CustodyEvent.objects.exists() and not Dispatch.objects.exists()
    request = dispatch.send(**args)
    for change in (
        {"tracking_number": "00045"},
        {"items": [f"slide:{material.slide.pk}"]},
        {"laboratory_revision_id": outside.pk + 100},
        {"test": args["test"].strip()},
    ):
        with pytest.raises(ValidationError):
            dispatch.send(**(args | change))
    assert Dispatch.objects.get() == request


@override_settings(TIME_ZONE="Pacific/Kiritimati")
def test_reasoned_correction_then_reporting_cancellation(
    supervisor,
    histotechnologist,
    case,
    material,
    outside,
    inside,
):
    args = sending(histotechnologist, case, outside, material.direct, material.slide)
    request = dispatch.send(**args)
    stale = decision(supervisor, request, "cancel")
    corrected = correction(supervisor, request, test="Synthetic new text", tracking_number="000099")
    with pytest.raises(ValidationError):
        dispatch.correct(**correction(supervisor, request))
    with pytest.raises(ValidationError):
        dispatch.correct(**(corrected | {"reason": "\t"}))
    saved = dispatch.correct(**corrected)
    assert dispatch.correct(**corrected) == saved
    assert saved.sequence == 2 and saved.time_zone == "Pacific/Kiritimati"
    assert saved.reason == corrected["reason"] and saved.actor == supervisor
    assert request.revisions.get(sequence=1).test == args["test"]
    with pytest.raises(ValidationError):
        dispatch.cancel(**stale)
    with pytest.raises(ValidationError):
        dispatch.correct(**(corrected | {"reason": "Changed decision."}))
    early = scanning(supervisor, request, inside)
    cancelling = decision(supervisor, request, "cancel")
    stopped = dispatch.cancel(**cancelling)
    assert dispatch.cancel(**cancelling) == stopped
    assert stopped.sequence == 3 and stopped.tracking_number == saved.tracking_number
    assert not read.reportable().exists() and read.outstanding().count() == 2
    assert CustodyEvent.objects.count() == 2
    with pytest.raises(ValidationError):
        returns.scan(**early)
    page = read.detail(supervisor, case.pk, request.pk)
    assert not any((page.cancel_token, page.correct_token, page.void_token))
    assert page.row.action == "cancelled" and page.row.test == saved.test
    returns.scan(**scanning(supervisor, request, inside, position=1))
    assert read.outstanding().count() == 1
    returns.scan(**scanning(supervisor, request, inside))
    assert not read.outstanding().exists()
    immediate()


def test_void_restores_the_reviewed_place_or_unknown(
    supervisor,
    case,
    material,
    outside,
    inside,
    histotechnologist,
):
    old = location(supervisor, "OLD")
    move(supervisor, case, material.block, old)
    move(supervisor, case, material.slide, inside.location)
    request = dispatch.send(
        **sending(histotechnologist, case, outside, material.block, material.direct, material.slide)
    )
    stale = decision(supervisor, request, "void")
    edit(supervisor, old, is_active=False)
    with pytest.raises(ValidationError):
        dispatch.void(**stale)
    histotechnologist.is_active = False
    histotechnologist.save(update_fields=["is_active"])
    fields = decision(supervisor, request, "void")
    saved = dispatch.void(**fields)
    assert saved == dispatch.void(**fields) and saved.action == "voided"
    assert not read.reportable().exists() and not read.outstanding().exists()
    assert not ReturnAttempt.objects.exists()
    for line in request.lines.all():
        correction_event = CustodyEvent.objects.get(previous=line.sent)
        assert correction_event.action == "corrected"
        expected = inside if line.kind == "slide" and line.item_id == material.slide.pk else None
        assert correction_event.destination == expected
        assert correction_event.handled_at == line.sent.handled_at
        assert (
            correction_event.actor == supervisor and correction_event.handler == histotechnologist
        )
        assert correction_event.reason == fields["reason"]
    immediate()
    again = dispatch.send(**sending(supervisor, case, outside, material.block))
    assert again.sequence == 2 and read.outstanding().get().dispatch_id == again.pk
    immediate()


def test_location_lab_retirement_and_ordinary_custody(
    supervisor,
    case,
    material,
    outside,
    inside,
):
    old = sending(supervisor, case, outside, material.block)
    lab = outside.laboratory
    directory.update_laboratory(
        actor=supervisor,
        laboratory_id=lab.pk,
        expected_revision=lab.revision,
        name="New synthetic name",
        address=lab.address,
        location_revision_id=outside.location_revision_id,
        is_active=True,
        reason="Reviewed details.",
    )
    with pytest.raises(ValidationError):
        dispatch.send(**old)
    current = lab.revisions.get(revision=2)
    move(supervisor, case, material.block, outside.location_revision.location)
    with pytest.raises(ValidationError):
        dispatch.send(**sending(supervisor, case, current, material.block))
    move(supervisor, case, material.block, inside.location, correction=True, reason="Wrong place.")
    request = dispatch.send(**sending(supervisor, case, current, material.block))
    assert request.lines.get().sent.previous.action == "corrected"
    stale = scanning(supervisor, request, inside)
    edit(supervisor, outside.location_revision.location, is_active=False)
    assert not read.options(supervisor, case.pk).laboratories
    with pytest.raises(ValidationError):
        returns.scan(**stale)
    assert returns.scan(**scanning(supervisor, request, inside)).returned.source.revision == 2
    assert read.detail(supervisor, case.pk, request.pk).row.laboratory.name == current.name
    immediate()


def test_new_handover_and_inactive_material_require_review(
    supervisor,
    case,
    material,
    outside,
    inside,
    accessioner,
    reason,
):
    old = sending(supervisor, case, outside, material.slide)
    move(supervisor, case, material.slide, inside.location)
    with pytest.raises(ValidationError):
        dispatch.send(**old)
    reject(supervisor, case, material.slide, to_cut_again=False)
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=material.uncut.pk,
        expected_revision=1,
        reason="Example retirement.",
    )
    for item in (material.slide, material.uncut):
        with pytest.raises(ValidationError):
            dispatch.send(**sending(supervisor, case, outside, item, material.direct))
    issue = raised(accessioner, case, reason, material.part)
    # The existing hold rule leaves custody available. Rejection removes every descendant.
    request = dispatch.send(**sending(supervisor, case, outside, material.direct))
    returns.scan(**scanning(supervisor, request, inside))
    decided(accessioner, issue, "reject", reviewed_material=True)
    for item in (material.block, material.aside, material.direct):
        with pytest.raises(ValidationError):
            dispatch.send(**sending(supervisor, case, outside, item))
    immediate()


def test_internal_work_holds_exact_items(supervisor, case, material, roster, outside):
    direct = roster[1]
    run = processing.start(supervisor, material.block)
    processing.scan(supervisor, run)
    staining.scan(supervisor, staining.start(supervisor, direct), direct)
    for item in (material.block, direct):
        with pytest.raises(ValidationError):
            dispatch.send(**sending(supervisor, case, outside, item, material.aside))
    assert not Dispatch.objects.exists()
    dispatch.send(**sending(supervisor, case, outside, material.aside))
    immediate()


@pytest.mark.parametrize("use_slide", [False, True])
def test_outstanding_order_blocks_only_its_material(
    slide_case, outside, signer, supervisor, use_slide
):
    case, slide = slide_case
    item = slide if use_slide else slide.block
    fields = placement(case, slide, signer, source=f"{item._meta.model_name}:{item.pk}")
    order = orders.place(**fields)
    with pytest.raises(ValidationError):
        dispatch.send(**sending(supervisor, case, outside, item))
    orders.cancel(**action(signer, order, "cancel"), reason="Synthetic cancellation.")
    dispatch.send(**sending(supervisor, case, outside, item))
    immediate()


@pytest.mark.usefixtures("renderer")
def test_signing_while_out_and_sending_after_signature(
    slide_case, outside, inside, signer, supervisor
):
    case, slide = slide_case
    request = dispatch.send(**sending(supervisor, case, outside, slide))
    stale = scanning(supervisor, request, inside)
    unsigned = sending(supervisor, case, outside, slide.block)
    sign(signer, case)
    for operation, fields in ((dispatch.send, unsigned), (returns.scan, stale)):
        with pytest.raises(ValidationError):
            operation(**fields)
    returned = returns.scan(**scanning(supervisor, request, inside))
    later = dispatch.send(**sending(supervisor, case, outside, slide.block))
    assert returned.target_id and later.revisions.get().target_id == returned.target_id
    assert not request.revisions.get().target_id
    returns.scan(**scanning(signer, later, inside))
    immediate()


def test_cancelled_case_keeps_history_only(case, material, supervisor, outside, inside):
    request = dispatch.send(**sending(supervisor, case, outside, material.direct))
    returns.scan(**scanning(supervisor, request, inside))
    stale = correction(supervisor, request, test="Update")
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Synthetic duplicate.")
    page = read.detail(supervisor, case.pk, request.pk)
    assert page.lines[0].attempts[0].outcome == "matched" and not page.can_change
    assert not page.row.reportable and not read.case_panel(supervisor, case).can_send
    with pytest.raises(ValidationError):
        dispatch.correct(**stale)
    with pytest.raises(Case.DoesNotExist):
        read.options(supervisor, case.pk)
    immediate()


def test_case_summary_and_detail_query_budgets(case, material, supervisor, outside, inside):
    def measures(request):
        with CaptureQueriesContext(connection) as summary:
            rows = read.case_panel(supervisor, case).rows
            assert all(row.laboratory.name for row in rows)
        with CaptureQueriesContext(connection) as history:
            page = read.detail(supervisor, case.pk, request.pk)
            assert all(line.identifier for line in page.lines)
        for field in ("password", "birth_date", "family_name", "container_label", "content_sha256"):
            assert field not in str(list(summary) + list(history))
        return len(summary), len(history)

    first = dispatch.send(**sending(supervisor, case, outside, material.block))
    small = measures(first)
    returns.scan(**scanning(supervisor, first, inside))
    for item in (material.uncut, material.direct, material.slide):
        dispatch.send(**sending(supervisor, case, outside, item))
    batch = dispatch.send(**sending(supervisor, case, outside, material.block, material.aside))
    for _ in range(4):
        returns.scan(**(scanning(supervisor, batch, inside) | {"identifier": "Unmatched"}))
    dispatch.correct(**correction(supervisor, batch, tracking_number="001111"))
    assert measures(batch) == small
    assert small[0] <= 7 and small[1] <= 15


def test_part_correction_invalidates_open_void_and_return(
    case, material, supervisor, outside, inside
):
    request = dispatch.send(**sending(supervisor, case, outside, material.direct))
    void = decision(supervisor, request, "void")
    scan = scanning(supervisor, request, inside)
    issued.correct_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=material.part.pk,
        reason="Synthetic correction.",
        site_text="Corrected example site",
    )
    for operation, submitted in ((dispatch.void, void), (returns.scan, scan)):
        with pytest.raises(ValidationError):
            operation(**submitted)
    assert read.outstanding().get().dispatch_id == request.pk
    dispatch.void(**decision(supervisor, request, "void"))
    immediate()
