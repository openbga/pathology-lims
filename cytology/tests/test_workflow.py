"""The route belongs to the accession, independent of the code or any later work."""

from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from cases.models import Case
from cases.numbering import take_number
from catalog.models import CaseKind, CaseType, SpecimenType
from catalog.services import CYTOLOGY_FIXED, PREFIX_FIXED, update_case_type
from core.models import AuditEvent
from cytology.models import Workflow
from cytology.permissions import can_review, can_screen, require_reviewer, require_screener
from cytology.workflow import has_workflow, require_workflow
from histology.tests.helpers import accession_case

pytestmark = pytest.mark.django_db
NONGYN = CaseKind.NONGYN_CYTOLOGY


def change_type(actor, case_type, **changes):
    return update_case_type(
        actor=actor,
        case_type_id=case_type.pk,
        expected_revision=case_type.revision,
        reason="Correct the reference list.",
        **changes,
    )


@pytest.mark.parametrize("kind", CaseKind.values)
def test_the_locked_kind_decides_even_with_a_misleading_code(accessioner, route_args, kind):
    case_type = CaseType.objects.create(
        code="CUSTOM" if kind == NONGYN else "NONGYN", name="Local type", kind=kind, prefix="X"
    )
    args = route_args(case_type=case_type, submission_id=uuid4())
    if kind == CaseKind.CLINICAL:
        args["parts"] = [{"specimen_type": SpecimenType.objects.create(code="CSF", name="CSF")}]
    case = accession_case(actor=accessioner, **args)
    assert accession_case(actor=accessioner, **args) == case
    assert has_workflow(case.pk) is (kind == NONGYN)
    assert Workflow.objects.count() == int(kind == NONGYN)
    if kind == NONGYN:
        require_workflow(case.pk)
        assert case.cytology_workflow.pk == case.pk
    else:
        with pytest.raises(ValidationError) as refusal:
            require_workflow(case.pk)
        assert refusal.value.code == "workflow"
        with pytest.raises(IntegrityError, match="Only accessioning"), transaction.atomic():
            Workflow.objects.create(case=case)
    event = AuditEvent.objects.get(action="case.accessioned")
    assert event.actor == case.created_by == accessioner
    assert event.object_id == str(case.pk) and event.after["case_type"] == case_type.pk
    assert not AuditEvent.objects.filter(object_type="cytology.workflow").exists()


def test_even_bulk_inserts_create_a_fixed_marker_and_rollback_removes_it(cyto_case):
    # Bypass both the service and Model.save for an otherwise valid new case.
    original = cyto_case.pk
    with transaction.atomic():
        cyto_case.pk = None
        cyto_case.submission_id = uuid4()
        cyto_case.year, cyto_case.sequence, cyto_case.number = take_number(
            cyto_case.case_type.prefix, timezone.now()
        )
        Case.objects.bulk_create([cyto_case])
        assert cyto_case.pk != original and has_workflow(cyto_case.pk)
        transaction.set_rollback(True)
    assert list(Workflow.objects.values_list("pk", flat=True)) == [original]
    for sql in (
        "UPDATE cytology_workflow SET case_id = case_id",
        "DELETE FROM cytology_workflow",
    ):
        with (
            pytest.raises(DatabaseError, match="cannot be updated or deleted"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(sql)
    assert has_workflow(original)


@pytest.mark.parametrize(
    ("start", "end"), [(NONGYN, CaseKind.SURGICAL), (CaseKind.SURGICAL, NONGYN)]
)
def test_used_type_cannot_switch_routes_in_a_form_service_or_sql(
    client, supervisor, accessioner, accession_args, surgical, start, end
):
    case_type = surgical
    if start != case_type.kind:
        case_type = change_type(supervisor, case_type, kind=start)
    case = accession_case(actor=accessioner, **accession_args(case_type=case_type))
    before = AuditEvent.objects.count()
    with pytest.raises(ValidationError) as refused:
        change_type(supervisor, case_type, kind=end)
    assert refused.value.message_dict == {"kind": [CYTOLOGY_FIXED]}
    with pytest.raises(ValidationError, match=PREFIX_FIXED):
        change_type(supervisor, case_type, prefix="X")
    with pytest.raises(IntegrityError, match="cannot switch"), transaction.atomic():
        CaseType.objects.filter(pk=case_type.pk).update(kind=end)
    assert AuditEvent.objects.count() == before

    client.force_login(supervisor)
    response = client.post(
        reverse("catalog:case-type-edit", args=[case_type.pk]),
        {
            "name": case_type.name,
            "kind": end,
            "prefix": case_type.prefix,
            "is_active": "on",
            "expected_revision": str(case_type.revision),
            "reason": "Change of kind.",
        },
    )
    assert response.status_code == 200 and CYTOLOGY_FIXED in response.content.decode()
    case_type.refresh_from_db()
    assert case_type.kind == start
    # Ordinary catalog changes, including other changes of kind, are unaffected.
    allowed = NONGYN if start == NONGYN else CaseKind.CONSULTATION
    edited = change_type(supervisor, case_type, kind=allowed, name="Edited", is_active=False)
    assert edited.kind == allowed and not edited.is_active
    assert has_workflow(case.pk) is (start == NONGYN)


@pytest.mark.parametrize(
    ("role", "screen", "review"),
    [
        ("admin", True, True),
        ("cytotechnologist", True, True),
        ("pathologist", False, True),
        ("pathologists_assistant", False, True),
        ("supervisor", False, True),
        ("histotechnologist", False, False),
        ("client_services", False, False),
        ("billing", False, False),
    ],
)
def test_only_screeners_write_and_review_adds_no_screening_grant(make_user, role, screen, review):
    actor = make_user("actor", role)
    assert can_screen(actor) is screen and can_review(actor) is review
    for permitted, check in ((screen, require_screener), (review, require_reviewer)):
        if permitted:
            check(actor)
        else:
            with pytest.raises(PermissionDenied):
                check(actor)
