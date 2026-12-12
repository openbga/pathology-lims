"""Scope, minimal records, current custody and the number of reads."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext

from cases.models import Case
from cases.tests import issued
from custody.models import CustodyEvent
from custody.selectors import case_panel, history
from custody.services import handover
from custody.tests.helpers import location, move, moves, scope
from histology.checking import reject_slide
from histology.microtomy import Cut, cut_slides
from histology.services import withdraw_block
from patients.services import create_patient
from reports.tests.conftest import sign

pytestmark = pytest.mark.django_db


def test_readers_are_staff_and_handover_authority_depends_on_the_material(
    make_user, clinic, case, material, supervisor
):
    place = location(supervisor)
    role_cases = {
        "supervisor": (True, True),
        "admin": (True, True),
        "pathologist": (True, True),
        "pathologists_assistant": (True, True),
        "histotechnologist": (True, True),
        "client_services": (True, False),
        "billing": (False, False),
        "cytotechnologist": (False, False),
    }
    before = moves(supervisor, case, material.slide, place)
    for role, (parts, descendants) in role_cases.items():
        user = make_user(f"reader-{role}", role)
        rows = case_panel(user, case)
        assert all(r.can_move is (parts if r.item.kind == "part" else descendants) for r in rows)
        for item, allowed in [(material.part, parts), (material.slide, descendants)]:
            page = history(user, **scope(case, item))
            assert bool(page.token) is allowed and bool(page.locations) is allowed
            if not allowed:
                with pytest.raises(PermissionDenied):
                    handover(**(before | {"actor": user} | scope(case, item)))
    for user in [
        make_user("portal-only", client=clinic),
        make_user("owner", is_superuser=True),
        make_user("inactive-reader", "supervisor", is_active=False),
    ]:
        with pytest.raises(PermissionDenied):
            case_panel(user, case)
        with pytest.raises(PermissionDenied):
            history(user, **scope(case, material.part))
        with pytest.raises(PermissionDenied):
            handover(**(before | {"actor": user}))
    assert not CustodyEvent.objects.exists()


def test_scope_checks_ancestry_kind_and_keys(case, another_case, material, supervisor):
    for item in (material.part, material.block, material.direct, material.slide):
        with pytest.raises(Case.DoesNotExist):
            history(supervisor, **scope(another_case, item))
    for change in [dict(kind="case"), dict(kind="other"), dict(item_id=True), dict(case_id=2**63)]:
        with pytest.raises(Case.DoesNotExist):
            history(supervisor, **(scope(case, material.part) | change))


def test_every_item_once_in_numeric_order_and_no_patient_details(
    case, material, supervisor, he, patient
):
    place = location(supervisor)
    move(supervisor, case, material.slide, place)

    def measures():
        with CaptureQueriesContext(connection) as queries:
            rows = case_panel(supervisor, case)
            identifiers = [row.item.identifier for row in rows]
            assert [str(row.location) for row in rows if row.location] == [str(place)]
        sql = " ".join(query["sql"] for query in queries)
        for field in (
            "container_label",
            "birth_date",
            "family_name",
            "clinical_history",
            "password",
        ):
            assert field not in sql
        return len(queries), identifiers

    small, labels = measures()
    assert labels == [
        f"{case.number}-{code}" for code in ["A", "A-1", "A1", "A1-1", "A1-2", "A2", "B"]
    ]
    cut_slides(
        actor=supervisor,
        case_id=case.pk,
        cuts=[Cut(material.uncut.pk, 1, 40)],
        kind="initial",
        stain=he.pk,
    )
    large, labels = measures()
    assert small == large <= 13
    assert labels[-4:] == [f"{case.number}-{code}" for code in ["A2-38", "A2-39", "A2-40", "B"]]
    page = history(supervisor, **scope(case, material.slide))
    assert patient.family_name not in str(page) and page.patient_id == patient.pk


def test_history_query_count_is_independent_of_the_chain(case, material, supervisor, assistant):
    place = location(supervisor)
    move(supervisor, case, material.direct, place)

    def read(count):
        with CaptureQueriesContext(connection) as queries:
            page = history(assistant, **scope(case, material.direct))
            assert len(page.events) == count
            for row in page.events:
                assert row.actor and str(row.destination)
        return len(queries)

    before = read(1)
    for _ in range(4):
        move(supervisor, case, material.direct, place, assistant)
    assert read(5) == before <= 12


@pytest.mark.parametrize("closed", ["cancelled", "signed"])
def test_closed_case_history_available_but_stale_form_cannot_change_it(
    closed, drafted, signer, supervisor, renderer
):
    case = drafted
    part = case.parts.first()
    place = location(supervisor)
    post = moves(supervisor, case, part, place)
    if closed == "signed":
        sign(signer, case)
    else:
        issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Synthetic duplicate.")
    with pytest.raises(ValidationError) as error:
        handover(**post)
    assert error.value.code == "closed"
    page = history(supervisor, **scope(case, part))
    assert page.closed and not page.token and not page.correction_token and not page.row.can_move
    assert not any(row.can_move for row in case_panel(supervisor, case))
    assert not CustodyEvent.objects.exists()


def test_rejected_slide_and_withdrawn_block_keep_history_but_refuse_handovers(
    case, material, supervisor
):
    place = location(supervisor)
    office = location(supervisor, "DESK", "office")
    for item in (material.uncut, material.direct):
        prior = move(supervisor, case, item, place)
        post = moves(supervisor, case, item, office)
        args = dict(
            actor=supervisor, case_id=case.pk, expected_revision=item.revision, reason="Test"
        )
        if item == material.direct:
            reject_slide(**args, slide_id=item.pk, to_cut_again=False)
        else:
            withdraw_block(**args, block_id=item.pk)
        with pytest.raises(ValidationError):
            handover(**post)
        page = history(supervisor, **scope(case, item))
        assert page.row.location == place and page.events[0].pk == prior.pk
        assert page.row.status and not page.token and not page.row.can_move


def test_a_patient_move_keeps_custody_and_invalidates_the_old_form(
    case, material, supervisor, female
):
    place = location(supervisor)
    move(supervisor, case, material.part, place)
    post = moves(supervisor, case, material.part, None, correction=True, reason="Wrong place.")
    patient = create_patient(actor=supervisor, sex=female, family_name="Zzexample")
    issued.move_case(
        actor=supervisor, case_id=case.pk, to_patient=patient.pk, reason="Corrected the link."
    )
    with pytest.raises(ValidationError, match="changed"):
        handover(**post)
    page = history(supervisor, **scope(case, material.part))
    assert page.patient_id == patient.pk and page.row.location == place
    assert "Zzexample" not in str(page)


def test_accessioner_can_transfer_a_part_and_losing_the_role_denies_an_exact_retry(
    case, material, supervisor, accessioner, assistant
):
    bench = location(supervisor)
    request = moves(accessioner, case, material.part, bench, assistant)
    entry = handover(**request)
    assert entry.actor == accessioner and entry.handler == assistant
    assert handover(**request) == entry
    accessioner.groups.clear()
    with pytest.raises(PermissionDenied):
        handover(**request)
    assert CustodyEvent.objects.get().pk == entry.pk


def test_a_correction_can_retain_an_inactive_handler_without_assigning_new_work(
    case, material, supervisor, assistant
):
    bench = location(supervisor)
    office = location(supervisor, "DESK", "office")
    prior = move(supervisor, case, material.direct, bench, assistant)
    assistant.is_active = False
    assistant.save()
    corrected = move(
        supervisor, case, material.direct, office, correction=True, reason="Wrong location."
    )
    assert corrected.handler == assistant and corrected.handled_at == prior.handled_at
    with pytest.raises(ValidationError, match="active member"):
        move(supervisor, case, material.direct, bench, assistant)
