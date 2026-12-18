"""Ordinary review remains available only to cases on their original routes."""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from cases.models import Case
from cases.numbering import take_number
from cases.selectors import case_facts, readable_cases
from cases.status import ACCESSIONED, status_of
from catalog.models import CaseKind, CaseType
from core.models import AccessRecord, AuditEvent
from cytology import coverage
from histology.checking import send_back
from histology.models import SendBack
from histology.queues import in_fixative_since_before
from histology.selectors import grossing_queue
from histology.status import READY_FOR_REVIEW, ready_for_review, slides_complete
from histology.tests.helpers import accession_case
from histology.tests.test_dashboard import dashboard, figures, placed_in_fixative
from reports.models import Report
from reports.selectors import preview_content, signing_blockers
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import nothing_signed, part_ids, sign
from signout.diagnosis import remove_diagnosis, review_evidence, save_diagnosis
from signout.models import Diagnosis
from signout.permissions import GYNECOLOGY_UNAVAILABLE
from signout.selectors import HISTOLOGY, READY, unassigned_cases, worklist_cases
from signout.services import take_case
from signout.tests.conftest import gross_all
from signout.tests.test_review_diagnosis_round1_interface import content, descendants, main

pytestmark = pytest.mark.django_db


@pytest.fixture
def local_type():
    return CaseType.objects.create(
        code="LOCAL", name="Local cytology", kind=CaseKind.GYN_CYTOLOGY, prefix="L"
    )


@pytest.fixture
def routed(accessioner, accession_args, local_type):
    return accession_case(actor=accessioner, **accession_args(case_type=local_type))


def test_grossing_and_review_queues_follow_the_route(
    client, routed, case, accessioner, lab, signer
):
    lab.fixative_limit_hours = 1
    lab.save(update_fields=["fixative_limit_hours"])
    now = timezone.now()
    placed_in_fixative(accessioner, routed.parts.all(), now - timedelta(hours=8))
    placed_in_fixative(accessioner, case.parts.all(), now - timedelta(hours=2))
    assert grossing_queue(signer).get()["case_pk"] == case.pk
    assert readable_cases(signer).filter(in_fixative_since_before(now)).get() == case.pk
    shown = figures(dashboard(client, signer))
    assert shown["cases_to_gross"]["count"] == shown["fixative_too_long"]["count"] == 1
    assert shown["fixative_too_long"]["oldest_at"] == now - timedelta(hours=2)
    facts = case_facts(signer, routed.pk)
    assert facts.gynecology_workflow and not facts.cytology_workflow
    assert facts.status == ACCESSIONED
    assert not unassigned_cases(signer, READY).exists()
    assert unassigned_cases(signer, HISTOLOGY).filter(pk=routed.pk).exists()
    assert (
        not readable_cases(signer)
        .filter(pk=routed.pk)
        .filter(slides_complete() | ready_for_review() | coverage.pending_screening())
        .exists()
    )


def test_case_links_the_bench_without_offering_diagnosis_or_issue(client, signer, routed):
    take_case(actor=signer, case_id=routed.pk, seen=None)
    client.force_login(signer)
    args = [routed.pk]
    case = client.get(reverse("cases:detail", args=args))
    links = {dict(link.attributes).get("href") for link in descendants(main(case), "a")}
    assert reverse("histology:case", args=args) not in links
    for route in ("histology:slides", "histology:staining-case"):
        assert reverse(route, args=args) in links
    bench = content(main(client.get(reverse("histology:staining-case", args=args))))
    assert "Screening and sign-out are unavailable" in bench
    assert "Screening pending" not in bench and "No slides recorded yet" in bench
    review = client.get(reverse("signout:case", args=args))
    assert "no-store" in review["Cache-Control"]
    assert review.context["mine"] and not review.context["can_draft"]
    assert not review.context["can_sign"]
    shown = content(main(review))
    assert GYNECOLOGY_UNAVAILABLE in shown
    assert "Not grossed yet" not in shown and "No draft saved yet" not in shown
    reads = AccessRecord.objects.filter(request_ref=review["X-Request-ID"])
    assert reads.get().patient_at_read_id == routed.patient_id
    for route in ("signout:diagnosis-new", "signout:preview", "reports:sign"):
        url = reverse(route, args=args)
        assert url.encode() not in review.content
        for response in (client.get(url), client.post(url, {"text": "Example."})):
            assert response.status_code == 404
            assert not AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).exists()
    assert not Diagnosis.objects.exists() and nothing_signed()


def test_assignment_and_signing_grants_never_make_the_route_reviewable(routed, signer, lab):
    case_id = routed.pk
    take_case(actor=signer, case_id=case_id, seen=None)
    assert worklist_cases(signer, signer.pk, HISTOLOGY).get() == routed
    assert not worklist_cases(signer, signer.pk, READY).exists()
    assert signing_blockers(signer, case_id) == (GYNECOLOGY_UNAVAILABLE,)
    with pytest.raises(Case.DoesNotExist):
        preview_content(signer, case_id)
    with pytest.raises(PermissionDenied):
        review_evidence(signer, case_id)
    with pytest.raises(ValidationError, match="not ready for review"):
        send_back(actor=signer, case_id=case_id, reason="Example.", seen_handoffs=0)
    with pytest.raises(ValidationError, match=GYNECOLOGY_UNAVAILABLE):
        save_diagnosis(actor=signer, case_id=case_id, parts=part_ids(routed), text="Example.")
    with pytest.raises(ValidationError, match=GYNECOLOGY_UNAVAILABLE):
        remove_diagnosis(actor=signer, case_id=case_id, diagnosis_id=1, expected_revision=1)
    with pytest.raises(ValidationError, match=GYNECOLOGY_UNAVAILABLE):
        sign(signer, routed, seen="")
    assert not AuditEvent.objects.filter(action__startswith="diagnosis.").exists()
    assert not Diagnosis.objects.exists() and not SendBack.objects.exists() and nothing_signed()


def test_direct_writes_cannot_start_review_or_a_report(routed, signer):
    now = timezone.now()
    for model, fields in (
        (SendBack, dict(sent_by=signer, reason="Example.")),
        (
            Diagnosis,
            dict(
                text="Example.",
                created_by=signer,
                updated_by=signer,
                created_at=now,
                updated_at=now,
            ),
        ),
        (Report, {}),
    ):
        with pytest.raises(IntegrityError) as refused, transaction.atomic():
            model.objects.create(case=routed, **fields)
        assert refused.value.__cause__.diag.constraint_name == "reports_gynecology_gate"
        assert not model.objects.exists()


def test_database_checks_rows_created_in_the_same_statement_as_the_accession(routed, signer):
    with (
        pytest.raises(IntegrityError) as refused,
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        year, sequence, number = take_number(routed.case_type.prefix, timezone.now())
        cursor.execute(
            """
            WITH added AS (
                INSERT INTO cases_case
                SELECT (jsonb_populate_record(c, jsonb_build_object(
                    'id', nextval(pg_get_serial_sequence('cases_case', 'id')),
                    'submission_id', %s::uuid, 'year', %s, 'sequence', %s, 'number', %s::text
                ))).* FROM cases_case c WHERE c.id = %s RETURNING id
            )
            INSERT INTO histology_sendback (case_id, sent_by_id, sent_at, reason, revision)
            SELECT id, %s, now(), 'Example.', 1 FROM added
            """,
            [uuid4(), year, sequence, number, routed.pk, signer.pk],
        )
    assert refused.value.__cause__.diag.constraint_name == "reports_gynecology_accession"
    assert Case.objects.count() == 1 and not SendBack.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_earlier_case_of_the_same_type_retains_ordinary_signing(
    accessioner, accession_args, local_type, assistant, signer, lab, synthetic_pdf
):
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    args = accession_args(case_type=local_type)
    try:
        executor.migrate([("cytology", "0003_screening")])
        legacy = accession_case(actor=accessioner, **args)
    finally:
        MigrationExecutor(connection).migrate(heads)
    current = accession_case(actor=accessioner, **args)
    assert not case_facts(signer, legacy.pk).gynecology_workflow
    assert grossing_queue(assistant).get()["case_pk"] == legacy.pk
    gross_all(assistant, legacy)
    assert status_of(signer, legacy) == READY_FOR_REVIEW
    take_case(actor=signer, case_id=legacy.pk, seen=None)
    save_diagnosis(actor=signer, case_id=legacy.pk, parts=part_ids(legacy), text="Example.")
    assert sign(signer, legacy).number == f"{legacy.number}-R1"
    assert status_of(signer, current) == ACCESSIONED
    try:
        with pytest.raises(DatabaseError, match="Refusing to unapply reports.0019"):
            MigrationExecutor(connection).migrate([("reports", "0018_cytology_review")])
    finally:
        MigrationExecutor(connection).migrate(heads)
