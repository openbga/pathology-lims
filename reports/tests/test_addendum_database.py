"""PostgreSQL guards for signed additions, including writers outside the release service."""

import json
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.loader import MigrationLoader
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent, SignOff
from reports import content
from reports.models import ReportFile, ReportVersion
from reports.services import preview_addendum
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import sign
from reports.tests.test_database import at_commit, guard, insert_file, insert_version, run
from reports.tests.test_review_round1_storage import applied, archive, migrate, restore_release

pytestmark = pytest.mark.django_db

REPORTS_MIGRATION = "0008_report_addenda"
CORE_MIGRATION = "0011_addendum_signed"


@pytest.fixture
def original(drafted, signer, synthetic_pdf):
    sign(signer, drafted)
    return ReportVersion.objects.with_content().get()


def raw_document(target, signer):
    body = content.addendum(json.loads(target.content), sequence=2, text="Supplemental findings.")
    return content.signed(
        body, signer_id=signer.pk, signer_name=signoffs.name_of(signer), signed_at=target.signed_at
    )


def raw_addendum(target, signer, *, row=None, document=None, at=None, meaning="addendum_signed"):
    """Every column, checksum and sign-off agrees except the fact the test changes."""
    return insert_version(
        target.report.case,
        signer,
        report_id=target.report_id,
        row={
            "number": f"{target.report.case.number}-R2",
            "kind": "addendum",
            "sequence": 2,
            "supplements_id": target.pk,
            **(row or {}),
        },
        document=document or raw_document(target, signer),
        signoff={"meaning": meaning},
        at=at or target.signed_at,
    )[0]


def test_a_raw_supplement_with_a_tied_clock_is_accepted_and_immutable(original, signer):
    later = raw_addendum(original, signer)
    insert_file(later)
    at_commit()
    assert ReportVersion.objects.get(pk=later).supplements_id == original.pk
    for sql in (
        "UPDATE reports_reportversion SET supplements_id = NULL WHERE id = %s",
        "UPDATE reports_reportversion SET content = content WHERE id = %s",
        "DELETE FROM reports_reportversion WHERE id = %s",
        "DELETE FROM reports_reportfile WHERE version_id = %s",
    ):
        with pytest.raises(IntegrityError, match="never changed or deleted"), transaction.atomic():
            run(sql, [later])


def test_an_original_can_neither_name_a_target_nor_include_an_addition(another_case, signer):
    for option in (
        {"row": {"supplements_id": 1}},
        {"document": {"addition": None}},
        {"document": {"addition": {"text": "New."}}},
    ):
        with pytest.raises(IntegrityError, match="An original report"), transaction.atomic():
            insert_version(another_case, signer, **option)
    assert not SignOff.objects.exists()


def test_the_target_must_be_an_earlier_version_of_the_same_report(original, another_case, signer):
    foreign, _ = insert_version(another_case, signer)
    insert_file(foreign)
    for target in (None, foreign, foreign + 1000):
        with pytest.raises(IntegrityError, match="earlier version"), transaction.atomic():
            raw_addendum(original, signer, row={"supplements_id": target})
    assert ReportVersion.objects.count() == 2


def test_a_supplement_requires_the_new_meaning_and_a_file(original, signer):
    with pytest.raises(IntegrityError, match="sign-off that signed it"), transaction.atomic():
        raw_addendum(original, signer, meaning="signed_out")
    document = raw_document(original, signer)
    document["signature"]["meaning"] = "Signed out"
    with pytest.raises(IntegrityError, match="content is its own"), transaction.atomic():
        raw_addendum(original, signer, document=document)
    with pytest.raises(IntegrityError, match="written with its PDF"), transaction.atomic():
        raw_addendum(original, signer)
        at_commit()
    with pytest.raises(IntegrityError, match="times never go backwards"), transaction.atomic():
        raw_addendum(original, signer, at=original.signed_at - timedelta(microseconds=1))
    assert ReportVersion.objects.count() == SignOff.objects.count() == 1


def test_an_addendum_signature_cannot_be_left_on_another_record(signer):
    with pytest.raises(IntegrityError, match="the one a report version"), transaction.atomic():
        signoffs.sign(
            signer=signer,
            meaning="addendum_signed",
            record_id=1,
            record_type="cases.case",
            facts={},
        )
        at_commit("reports_signoff_signs_its_version")
    assert not SignOff.objects.exists()


@pytest.mark.parametrize(
    "path, value",
    [
        ("addition", None),
        ("addition.target", "S26-999999-R1"),
        ("addition.text", None),
        ("addition.text", ""),
        ("addition.text", "\n\t "),
        ("addition.text", "\u00a0"),
        ("addition.text", 123),
        ("addition.results", None),
        ("addition.results", False),
        ("addition.results", " "),
        ("addition.results", "The list does not mention these results."),
        ("addition.original.version.number", "S26-999999-R1"),
        ("addition.original.signature.signer.name", "Someone else"),
        ("addition.changes", ["Further-work results", "Addendum text"]),
        ("addition.changes", ["Addendum text", "Further-work results"]),
        ("addition.changes", ["Addendum text", "Diagnosis"]),
        ("addition.other", "Unlisted note."),
    ],
)
def test_the_target_attribution_explanation_and_exact_change_list_are_required(
    original, signer, path, value
):
    document = raw_document(original, signer)
    child = document
    *parents, field = path.split(".")
    for parent in parents:
        child = child[parent]
    child[field] = value
    with pytest.raises(IntegrityError, match="exact change list"), transaction.atomic():
        raw_addendum(original, signer, document=document)
    assert ReportVersion.objects.count() == 1


@pytest.mark.parametrize(
    "path,value",
    [
        ("signature.new", "Extra narrative."),
        ("signature.signer.extra", "Unlisted name."),
        ("version.sequence", 2.0),
    ],
)
def test_a_raw_signature_cannot_add_unlisted_fields_or_change_the_sequence_type(
    original, signer, path, value
):
    document = raw_document(original, signer)
    child = document
    *parents, field = path.split(".")
    for parent in parents:
        child = child[parent]
    child[field] = value
    with pytest.raises(IntegrityError, match="version and signature fields"), transaction.atomic():
        raw_addendum(original, signer, document=document)
    assert ReportVersion.objects.count() == 1


@pytest.mark.parametrize("field", ["text", "results"])
def test_database_refuses_an_overlong_added_section(original, signer, field):
    document = raw_document(original, signer)
    document["addition"][field] = "a" * 10001
    if field == "results":
        document["addition"]["changes"].append("Further-work results")
    with pytest.raises(IntegrityError, match="exact change list"), transaction.atomic():
        raw_addendum(original, signer, document=document)


@pytest.mark.parametrize("key", ["case", "patient", "laboratory", "parts", "diagnoses", "other"])
def test_no_context_or_findings_can_be_added_or_replaced(original, signer, key):
    document = raw_document(original, signer)
    document[key] = {"unexpected": "Altered."}
    with pytest.raises(IntegrityError, match="original findings"), transaction.atomic():
        raw_addendum(original, signer, document=document)
    assert ReportVersion.objects.count() == 1


def test_old_reports_without_the_full_signed_document_cannot_supply_findings(another_case, signer):
    # The original SQL contract checks the version and identity, not every report section.
    # A legacy or incomplete document must not be repaired from the live case.
    key, _ = insert_version(another_case, signer, at=timezone.now() - timedelta(seconds=1))
    insert_file(key)
    at_commit()
    with pytest.raises(ValidationError) as failure:
        preview_addendum(signer, another_case.pk, key, text="Additional text.")
    assert failure.value.code == "damaged"


@pytest.mark.parametrize("missing", ["identifier", "address"])
def test_legacy_versions_missing_a_printed_field_cannot_be_used_for_an_addendum(
    another_case, lab, signer, missing
):
    body = content.build(another_case.pk)
    del body["patient" if missing == "identifier" else "laboratory"][missing]
    key, _ = insert_version(another_case, signer, document=body)
    insert_file(key)
    at_commit()
    with pytest.raises(ValidationError) as failure:
        preview_addendum(signer, another_case.pk, key, text="Additional text.")
    assert failure.value.code == "damaged"
    assert missing not in str(failure.value)


def test_reverse_guards_preserve_an_addendum_and_its_audit(signer, drafted, original):
    run(guard("core", CORE_MIGRATION))
    run(guard("reports", REPORTS_MIGRATION))
    addendum(signer, drafted, original)
    for app, name in (("core", CORE_MIGRATION), ("reports", REPORTS_MIGRATION)):
        with pytest.raises(DatabaseError, match=f"Refusing to unapply {app}"), transaction.atomic():
            run(guard(app, name))
    assert ReportVersion.objects.count() == SignOff.objects.count() == 2


def test_reverse_guard_also_keeps_an_addendum_audit_without_a_version(signer):
    AuditEvent.objects.create(
        actor=signer,
        action="report.addendum_signed",
        object_type="reports.reportversion",
        object_id="12",
    )
    with pytest.raises(DatabaseError, match="Refusing to unapply reports"), transaction.atomic():
        run(guard("reports", REPORTS_MIGRATION))


@pytest.mark.django_db(transaction=True)
def test_a_real_reverse_preserves_existing_originals_and_stops_after_the_first_addendum(
    signer, drafted, original
):
    latest = applied()
    stored = archive(ReportVersion, ReportFile, SignOff)
    prior = ("reports", "0007_delivery_history")
    with restore_release():
        migrate(prior)
        assert ("reports", REPORTS_MIGRATION) not in applied()
    assert applied() == latest
    assert archive(ReportVersion, ReportFile, SignOff) == stored
    addendum(signer, drafted, original)
    history = archive(ReportVersion, ReportFile, SignOff, AuditEvent)
    release = ("reports", REPORTS_MIGRATION)
    apps = MigrationLoader(connection).project_state(nodes=[release]).apps
    models = [apps.get_model(model._meta.label) for model in history]
    historical = archive(*models)
    with restore_release():
        with pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0008"):
            migrate(prior)
        assert release in applied()
        assert archive(*models) == historical
    assert applied() == latest
    assert archive(ReportVersion, ReportFile, SignOff, AuditEvent) == history
