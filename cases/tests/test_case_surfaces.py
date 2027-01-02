"""What consumers can read from case scope, receipt and mutation locks."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields
from threading import Event
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Q
from django.test.utils import CaptureQueriesContext

from accounts.models import User
from attachments.owners import kind_of
from cases import status
from cases.models import Case, Part
from cases.selectors import case_references, readable_cases
from cases.services import accession_case, accession_receipt, lock_case_parts
from patients.services import add_identifier, create_patient


def test_mutation_and_owner_references_carry_only_the_fields_their_callers_need(
    accessioner, viewer_accessioner, billing, accession_args
):
    args = accession_args()
    key = uuid4()
    receipt, created = accession_receipt(
        actor=accessioner,
        submission_id=key,
        demonstration=True,
        **{**args, "parts": args["parts"] * 2},
    )
    retry, again = accession_receipt(actor=accessioner, submission_id=key, **args)
    assert created and not again and retry == receipt
    assert {f.name for f in fields(receipt)} == {
        "pk",
        "number",
        "is_demonstration",
        "year",
        "sequence",
    }
    assert not hasattr(receipt, "patient") and not hasattr(Case, "age_text")
    assert list(readable_cases(billing)) == [receipt.pk]
    ref = case_references(billing).get(pk=receipt.pk)
    kind = kind_of("cases.case")
    assert kind.readable(billing).get(pk=receipt.pk) == ref
    assert ref._fields == ("pk", "number", "is_demonstration")
    assert kind.display_name(ref) == str(receipt) == f"{receipt.number} (demonstration)"
    ids = list(
        Part.objects.filter(case_id=receipt.pk).order_by("-sequence").values_list("pk", flat=True)
    )
    for reader in (billing, viewer_accessioner):
        with CaptureQueriesContext(connection) as queries:
            locked, parts = lock_case_parts(
                actor=reader, case_id=receipt.pk, part_ids=[*ids, ids[0]]
            )
        assert {f.name for f in fields(locked)} == {"pk", "revision", "status"}
        assert (locked.pk, locked.revision, locked.status) == (receipt.pk, 1, "accessioned")
        assert [(p.pk, p.case_id, p.sequence, p.designator, p.revision) for p in parts] == [
            (ids[1], receipt.pk, 1, "A", 1),
            (ids[0], receipt.pk, 2, "B", 1),
        ]
        assert {f.name for f in fields(parts[0])} == {
            "pk",
            "case_id",
            "sequence",
            "designator",
            "revision",
        }
        sql = " ".join(q["sql"] for q in queries.captured_queries)
        for column in (
            "age_value",
            "age_unit",
            "age_range_upper_years",
            "sex_label",
            "container_label",
            "patients_patient",
        ):
            assert column not in sql


def test_lock_denies_the_same_scope_for_existing_and_missing_cases(
    make_user, clinic, accessioner, accession_args
):
    receipt = accession_case(actor=accessioner, **accession_args())
    for actor in (make_user("no-roles"), make_user("portal", client=clinic)):
        for pk in (receipt.pk, receipt.pk + 1000, "invalid"):
            with pytest.raises(PermissionDenied):
                lock_case_parts(actor=actor, case_id=pk)


def test_requisition_lookup_distinguishes_number_and_number_shaped_identifier(
    accessioner,
    accession_args,
    patient,
    female,
    mrn,
):
    other = create_patient(actor=accessioner, family_name="Synthetic alternative", sex=female)
    by_number = accession_case(
        actor=accessioner, **accession_args(patient_lookup=patient.number.lower())
    )
    assert Case.objects.get(pk=by_number.pk).patient_id == patient.pk
    with pytest.raises(ValidationError, match="identifier changed"):
        accession_case(
            actor=accessioner, **accession_args(patient=other.pk, patient_lookup=patient.number)
        )
    add_identifier(
        actor=accessioner, patient_id=other.pk, scheme=mrn, issuer="", value=patient.number
    )
    by_identifier = accession_case(
        actor=accessioner, **accession_args(patient=other.pk, patient_lookup=patient.number)
    )
    assert Case.objects.get(pk=by_identifier.pk).patient_id == other.pk


@pytest.mark.django_db(transaction=True)
def test_lock_status_and_revisions_include_changes_committed_while_waiting(
    accessioner,
    accession_args,
    monkeypatch,
):
    receipt = accession_case(actor=accessioner, **accession_args())
    monkeypatch.setattr(status, "STAGES", list(status.STAGES))
    revised = Part.objects.filter(case_id=OuterRef("pk"), revision__gt=1)
    status.register_stage("revised", "Revised", Q(Exists(revised)))
    attempting = Event()

    def observe_lock(execute, sql, params, many, context):
        if "FOR UPDATE" in sql and '"cases_case"' in sql:
            attempting.set()
        return execute(sql, params, many, context)

    def read_after_lock():
        try:
            actor = User.objects.get(pk=accessioner.pk)
            with transaction.atomic(), connection.execute_wrapper(observe_lock):
                return lock_case_parts(actor=actor, case_id=receipt.pk)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            Case.objects.select_for_update().only("pk").get(pk=receipt.pk)
            future = executor.submit(read_after_lock)
            assert attempting.wait(10)
            Part.objects.filter(case_id=receipt.pk).update(revision=2)
            Case.objects.filter(pk=receipt.pk).update(revision=2)
        locked, parts = future.result(timeout=10)
    assert (locked.revision, locked.status) == (2, "revised")
    assert [part.revision for part in parts] == [2]


@pytest.mark.django_db
def test_demonstration_cases_use_only_the_patient_ids_the_seed_supplies(monkeypatch):
    from django.core.management import call_command

    from cases.seed import DEMO_CASES, DEMO_SCREENING_CASES, DEMO_SEND_OUT_CASES, seed_records
    from clients.models import Client
    from core.seeding import SeedContext
    from patients.models import Patient

    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    call_command("seed_demo", verbosity=0)
    eligible = list(
        Patient.objects.filter(is_demonstration=True, is_active=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    )

    def case_patients():
        return list(Case.objects.order_by("pk").values_list("patient_id", flat=True))

    expected = [eligible[spec.patient_index] for spec in DEMO_CASES]
    assert len(expected) == 20
    expected.extend(eligible[spec.patient_index] for spec in DEMO_SCREENING_CASES.values())
    expected.extend(eligible[spec.patient_index] for spec in DEMO_SEND_OUT_CASES.values())
    assert len(expected) == 25
    # The clinical cases are of DEMO-REQ-003's and DEMO-REQ-005's patients (clinical.seed).
    expected.extend((expected[2], expected[4]))
    assert case_patients() == expected
    ctx = SeedContext(
        password="",
        created={
            "clients": {"EXDERM": Client.objects.get(account_number="EXDERM")},
            "patients": (),
        },
    )
    seed_records(ctx)
    assert case_patients() == expected
    # A run that supplies a patient finds each example by its own identity (its submission id,
    # cases.seed.demo_cases): an example seeded already is not accessioned again for it.
    ctx.created["patients"] = (eligible[2],)
    seed_records(ctx)
    assert case_patients() == expected


def test_case_patient_model_bindings_only_name_an_identity():
    """A permitted model import for a type check or an access record cannot grow a table read."""
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for path in root.glob("*.py"):
        tree = ast.parse(path.read_text())
        patient_names = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "patients.models"
            for alias in node.names
            if alias.name == "Patient"
        }
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                if not isinstance(child, ast.Name) or child.id not in patient_names:
                    continue
                assert isinstance(parent, ast.Call), (path.name, child.lineno)
                if parent.func is child:
                    assert path.name == "views.py" and not parent.args
                    assert [kw.arg for kw in parent.keywords] == ["pk"]
                else:
                    assert path.name == "services.py" and ast.unparse(parent.func) == "_pk"
                    assert parent.args[1] is child
