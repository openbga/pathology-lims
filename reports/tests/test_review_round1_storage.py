"""PostgreSQL report release, frozen history, and a populated upgrade from main (review round 1,
the reviewer's module adopted; SO03: a release agrees on its case, signer and checksums whatever
writes it)."""

import hashlib
import json
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Max

from cases import status
from consultations import reporting
from core import signoffs
from core.audit import record_event
from core.models import AccessRecord, AuditEvent, SignOff
from further_work.models import Order
from further_work.status import FURTHER_WORK
from reports import content, services
from reports.models import Report, ReportFile, ReportVersion
from reports.render import render_pdf
from reports.stage import SIGNED_OUT
from reports.tests.conftest import *  # noqa: F403 - the project's synthetic report fixtures
from reports.tests.conftest import grant_sign_out, part_ids, sign
from signout import diagnosis
from signout.models import Assignment, Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.services import assign_case
from signout.tests.test_review_round1_upgrade import historical_case_stages

pytestmark = pytest.mark.django_db(transaction=True)

# The pre-sign-out schema includes every local migration independent of this release.
# Reversing the release removes its later dependants too.
MIGRATIONS = (
    "0001_initial",
    "0002_report_database_rules",
    "0003_report_history_rules",
    "0004_release_agreement",
)
NEW = {("accounts", "0005_sign_out_cases"), ("core", "0006_signed_out_meaning")} | {
    ("reports", name) for name in MIGRATIONS
}


def archive(*models):
    return {model: list(model.objects.order_by("pk").values()) for model in models}


def historical_archive(target, *models):
    """Capture all columns present at the rollback target for the mid-upgrade check."""
    apps = MigrationLoader(connection).project_state(nodes=[target]).apps
    return archive(*(apps.get_model(model._meta.label) for model in models))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def check_release(case, signer):
    version = ReportVersion.objects.with_content().select_related("report", "signoff").get()
    saved = json.loads(version.content)
    file = ReportFile.objects.with_pdf().get(pk=version.pk)
    assert version.report.case_id == case.pk
    assert saved["case"]["number"] == case.number
    assert saved["version"] == {"number": f"{case.number}-R1", "sequence": 1, "kind": "original"}
    assert (version.number, version.sequence, version.kind) == (
        saved["version"]["number"],
        1,
        "original",
    )
    assert saved["signature"]["signer"] == {"id": signer.pk, "name": signoffs.name_of(signer)}
    # Recorded in the laboratory's zone (review round 1, SO09): the same instant.
    assert saved["signature"]["signed_at"] == content.local_instant(version.signed_at)
    assert version.signed_by_id == version.signoff.signed_by_id == signer.pk
    assert version.signed_at == version.signoff.signed_at
    assert signoffs.intact(version.signoff)
    assert version.signoff.record_id == version.pk
    assert version.signoff.record_type == "reports.reportversion"
    assert version.signoff.meaning == "signed_out"
    assert version.content_sha256 == sha(version.content.encode())
    assert file.size == len(file.pdf) and file.pdf_sha256 == sha(bytes(file.pdf))
    assert signoffs.signed(version.signoff)["record"] == {
        "case": case.number,
        "version": version.number,
        "content_sha256": version.content_sha256,
        "pdf_sha256": file.pdf_sha256,
    }
    return version


def migrate(*targets):
    executor = MigrationExecutor(connection)
    executor.migrate(list(targets))


@contextmanager
def restore_release():
    try:
        yield
    finally:
        # Normal migrate includes post_migrate, which restores the capability after a reverse.
        call_command("migrate", interactive=False, verbosity=0)


def applied():
    return set(MigrationRecorder(connection).applied_migrations())


def base_migrations():
    root = Path(services.__file__).resolve().parents[1]
    graph = MigrationLoader(None, ignore_no_migrations=True).graph
    local = {
        key
        for key, migration in graph.nodes.items()
        if Path(sys.modules[type(migration).__module__].__file__).resolve().is_relative_to(root)
        and ".venv" not in Path(sys.modules[type(migration).__module__].__file__).parts
    }
    latest = applied()
    assert NEW <= local <= latest
    dependants = {key for start in NEW for key in graph.backwards_plan(start)}
    return latest - dependants, latest


def test_upgrade_a_preexisting_assignment_and_draft_history_then_sign_it(
    ready_case, lab, pathologist, supervisor, renderer, fresh_limits
):
    prior, latest = base_migrations()
    current_stages = status.STAGES
    with restore_release():
        migrate(
            ("reports", None),
            ("core", "0005_access_record_emergency_use"),
            ("accounts", "0004_emergency_access_capability"),
        )
        assert applied() == prior
        # A reversal can leave a rendered model in the executor's state with newer
        # columns. Rebuild from the actual graph, excluding replaced migration names.
        loader = MigrationLoader(connection)
        historical = loader.project_state(nodes=list(prior & loader.graph.nodes.keys()))
        assert not Permission.objects.filter(codename="sign_out_cases").exists()
        assert Report._meta.db_table not in connection.introspection.table_names()
        assert Order._meta.db_table not in connection.introspection.table_names()
        with historical_case_stages(FURTHER_WORK, SIGNED_OUT, draft_case=ready_case):
            assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist, seen=None)
            a, b = part_ids(ready_case)
            first = diagnosis.save_diagnosis(
                actor=pathologist,
                case_id=ready_case.pk,
                parts=[a, b],
                text="First draft.",
            )
            diagnosis.save_diagnosis(
                actor=pathologist,
                case_id=ready_case.pk,
                parts=[b],
                text="Part B draft.",
                diagnosis_id=first.pk,
                expected_revision=1,
            )
            diagnosis.save_diagnosis(
                actor=pathologist,
                case_id=ready_case.pk,
                parts=[a],
                text="Part A draft.",
            )
        with transaction.atomic():
            previous = signoffs.sign(
                signer=supervisor,
                record_type="cases.case",
                record_id=ready_case.pk,
                meaning="reviewed",
                facts={"case": ready_case.number},
            )
        # The pre-sign-out table can have fewer columns than today's AccessRecord.
        # Check every column then in use and keep a real read to verify the upgrade.
        previous_access = historical.apps.get_model("core", "AccessRecord")
        read = previous_access.objects.create(
            account_id=pathologist.pk,
            capacity="laboratory",
            kind="record",
            object_type="cases.case",
            object_id=str(ready_case.pk),
        )
        tracked = (
            Assignment,
            Diagnosis,
            DiagnosisRevision,
            DiagnosisPart,
            AuditEvent,
            SignOff,
            previous_access,
        )
        before = archive(*tracked)
        call_command("migrate", interactive=False, verbosity=0)
        assert applied() == latest
        assert not reporting.marked(ready_case.pk)
        assert Order._meta.db_table in connection.introspection.table_names()
        assert status.STAGES is current_stages
        assert [
            stage.code for stage in current_stages if stage.code in (FURTHER_WORK, SIGNED_OUT)
        ] == [
            FURTHER_WORK,
            SIGNED_OUT,
        ]
        assert archive(*tracked) == before
        current_read = AccessRecord.objects.values().get(pk=read.pk)
        old_columns = {field.attname for field in previous_access._meta.concrete_fields}
        for column in current_read.keys() - old_columns:
            assert current_read[column] is None, column
        assert Permission.objects.get(codename="sign_out_cases").user_set.count() == 0
        assert signoffs.intact(SignOff.objects.get(pk=previous.pk))
        grant_sign_out(pathologist)
        sign(pathologist, ready_case)
        version = check_release(ready_case, pathologist)
        event = AuditEvent.objects.get(action="report.signed_out")
        assert (event.actor_id, event.object_id) == (pathologist.pk, str(version.pk))
        assert [
            (item["parts"], item["diagnosis"]) for item in json.loads(version.content)["diagnoses"]
        ] == [(["A"], "Part A draft."), (["B"], "Part B draft.")]
        signed_rows = archive(Report, ReportVersion, ReportFile, SignOff, DiagnosisRevision)
        # 0008 can reverse while only the original exists. Read every column of the
        # version at the point where 0004 refuses to reverse, then check the complete
        # current schema again after the upgrade restores the nullable link.
        release = MigrationLoader(connection).project_state(nodes=[("reports", MIGRATIONS[-1])])
        previous_version = release.apps.get_model("reports", "ReportVersion")
        historical_rows = archive(Report, previous_version, ReportFile, SignOff, DiagnosisRevision)
        with pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0004"):
            migrate(("reports", MIGRATIONS[1]))
        assert applied() >= NEW
        assert (
            archive(Report, previous_version, ReportFile, SignOff, DiagnosisRevision)
            == historical_rows
        )
    assert applied() == latest
    assert archive(Report, ReportVersion, ReportFile, SignOff, DiagnosisRevision) == signed_rows


@pytest.mark.parametrize(
    "level", [0, 1, 2, 3], ids=["tables", "row-rules", "history-rules", "release-rules"]
)
def test_each_real_reverse_keeps_a_report_access_record_without_report_rows(level, pathologist):
    with restore_release():
        migrate(("reports", MIGRATIONS[level]))
        row = AccessRecord.objects.create(
            account=pathologist,
            capacity="laboratory",
            kind="record",
            object_type="reports.reportversion",
            object_id="18",
        )
        before = archive(AccessRecord)
        earlier = MIGRATIONS[level - 1] if level else None
        with pytest.raises(DatabaseError, match=f"Refusing to unapply reports.{level + 1:04d}"):
            migrate(("reports", earlier))
        assert ("reports", MIGRATIONS[level]) in applied()
        assert archive(AccessRecord) == before and AccessRecord.objects.filter(pk=row.pk).exists()
        assert not Report.objects.exists()


def write_bundle(case, signer, adjacent, colleague, condition):
    """Prepare an original with the normal content builder and PDF renderer."""
    when = DiagnosisRevision.objects.filter(case=case).aggregate(at=Max("saved_at"))["at"]
    body = content.build(adjacent.pk if condition == "other_case_document" else case.pk)
    printed_signer = colleague if condition == "other_document_signer" else signer
    document = content.signed(
        body,
        signer_id=printed_signer.pk,
        signer_name=signoffs.name_of(printed_signer),
        signed_at=when,
    )
    as_text = content.canonical(document)
    pdf = render_pdf(document)
    report = Report.objects.create(case=case)
    pk = services._reserve_version_id()
    number = f"{case.number}-R2" if condition == "wrong_number" else f"{case.number}-R1"
    digest = (
        sha(b"Previous content") if condition == "wrong_content_checksum" else sha(as_text.encode())
    )
    facts = {
        "case": case.number,
        "version": number,
        "content_sha256": digest,
        "pdf_sha256": sha(pdf),
    }
    sign_values = {
        "signer": signer,
        "record_type": "reports.reportversion",
        "record_id": pk,
        "meaning": "signed_out",
        "signed_at": when,
        "facts": facts,
    }
    if condition in {"old_signoff_checksum", "other_signoff_display_name"}:
        # Model inputs from two different snapshots instead of the single reading used by sign().
        create = SignOff.objects.create

        def store(**values):
            if condition == "old_signoff_checksum":
                values["checksum"] = sha(b"Previous signature")
            else:
                values["signer_name"] = signoffs.name_of(colleague)
            return create(**values)

        with patch.object(SignOff.objects, "create", store):
            signature = signoffs.sign(**sign_values)
    else:
        signature = signoffs.sign(**sign_values)
    version = ReportVersion.objects.create(
        pk=pk,
        report=report,
        signed_by=signer,
        signed_at=when,
        signoff=signature,
        sequence=1,
        number=number,
        kind="original",
        content=as_text,
        content_sha256=digest,
    )
    if condition != "missing_file":
        ReportFile.objects.create(
            version=version,
            pdf=pdf,
            size=len(pdf),
            pdf_sha256=sha(b"Previous file") if condition == "wrong_pdf_checksum" else sha(pdf),
        )
    if condition == "extra_signoff":
        signoffs.sign(**sign_values)
    record_event(
        actor=signer,
        action=services.AUDIT_ACTION,
        obj=version,
        after={"case": case.number, "number": version.number, "signoff": signature.pk},
    )


@pytest.mark.parametrize(
    "condition",
    [
        "valid",
        "wrong_number",
        "wrong_content_checksum",
        "wrong_pdf_checksum",
        "missing_file",
        "extra_signoff",
        "other_case_document",
        "other_document_signer",
        "old_signoff_checksum",
        "other_signoff_display_name",
    ],
)
def test_a_complete_release_agrees_on_the_case_signer_and_checksums_at_commit(
    drafted, signer, another_case, pathologist_two, condition, renderer
):
    assert connection.get_autocommit()
    prior = archive(Report, ReportVersion, ReportFile, SignOff, DiagnosisRevision, AuditEvent)
    reached_commit = False
    try:
        with transaction.atomic():
            write_bundle(drafted, signer, another_case, pathologist_two, condition)
            reached_commit = True
    except IntegrityError:
        if condition == "valid":
            raise
        if condition in {"missing_file", "extra_signoff"}:
            assert reached_commit
        assert archive(*prior) == prior
        return
    # Even internally consistent digests must describe the same case, version and signature.
    version = check_release(drafted, signer)
    assert condition == "valid", f"Committed {condition} in release {version.number}."


def test_after_release_its_draft_and_links_stay_frozen_but_the_adjacent_case_stays_open(
    drafted, signer, another_case, supervisor, renderer
):
    sign(signer, drafted)
    version = check_release(drafted, signer)
    frozen = archive(
        Diagnosis, DiagnosisPart, DiagnosisRevision, ReportVersion, ReportFile, SignOff
    )
    row = Diagnosis.objects.filter(case=drafted).order_by("pk").first()
    with pytest.raises(ValidationError, match="past review"):
        diagnosis.remove_diagnosis(
            actor=signer, case_id=drafted.pk, diagnosis_id=row.pk, expected_revision=row.revision
        )
    with pytest.raises(IntegrityError, match="kept as they were signed"), transaction.atomic():
        row.links.filter(released_in__isnull=True).update(
            released_in=row.revision + 1, released_at=version.signed_at
        )
    assert archive(*frozen) == frozen
    assign_case(actor=supervisor, case_id=another_case.pk, pathologist=signer, seen=None)
    other = diagnosis.save_diagnosis(
        actor=signer,
        case_id=another_case.pk,
        parts=part_ids(another_case),
        text="Another draft.",
    )
    assert other.case_id == another_case.pk
    assert check_release(drafted, signer).content == version.content
