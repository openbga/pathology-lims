"""Agreement of ordinary synthetic releases across the round-one migration (review round 2, the
reviewer's module adopted). Its test of a version issued at f5132ef and then upgraded
(test_upgraded_facts_show_the_signing_time_printed_on_the_issued_pdf) is not adopted: f5132ef was
never an upgrade predecessor, so no conversion is written for it (the decision on SO09)."""

import hashlib
import json
import subprocess
import sys
from copy import copy
from datetime import datetime
from pathlib import Path
from types import ModuleType

import pytest
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.template import engines

from cases.tests.conftest import PASSWORD
from core import signoffs
from core.models import AccessRecord, AuditEvent, SignOff
from reports import models, services, stage
from reports.models import Report, ReportFile, ReportVersion
from reports.tests.conftest import *  # noqa: F403 - shared synthetic laboratory fixtures
from reports.tests.conftest import sign, signed_in

pytestmark = pytest.mark.django_db(transaction=True)
EARLIER = ("reports", "0003_report_history_rules")
AGREEMENT = ("reports", "0004_release_agreement")
ROOT = Path(services.__file__).resolve().parents[1]


def sql_intact(row, fields=None):
    """Evaluate a copy of the stored row with optional replacements, without writing it."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT reports_signoff_is_intact(jsonb_populate_record(s, %s::jsonb)) "
            "FROM core_signoff AS s WHERE s.id = %s",
            [json.dumps(fields or {}), row.pk],
        )
        return cursor.fetchone()[0]


def check_issued(case, signer):
    version = ReportVersion.objects.with_content().select_related("signoff", "report").get()
    file = ReportFile.objects.with_pdf().get(version=version)
    signed = version.signoff
    document = json.loads(version.content)
    assert version.report.case_id == case.pk
    assert document["case"]["number"] == case.number
    assert document["patient"]["number"] == case.patient.number
    assert document["version"] == {
        "sequence": version.sequence,
        "kind": version.kind,
        "number": version.number,
    }
    assert document["signature"]["signer"] == {"id": signer.pk, "name": signed.signer_name}
    assert document["signature"]["meaning"] == "Signed out"
    assert datetime.fromisoformat(document["signature"]["signed_at"]) == version.signed_at
    assert signed.signed_at == version.signed_at
    assert (signed.record_type, signed.record_id, signed.meaning) == (
        "reports.reportversion",
        version.pk,
        "signed_out",
    )
    assert signed.signed_by_id == version.signed_by_id == signer.pk
    assert sql_intact(signed) is True and signoffs.intact(signed)
    assert version.content_sha256 == hashlib.sha256(version.content.encode()).hexdigest()
    assert file.pdf_sha256 == hashlib.sha256(bytes(file.pdf)).hexdigest()
    assert file.size == len(file.pdf)
    assert signoffs.signed(signed)["record"] == {
        "case": case.number,
        "version": version.number,
        "content_sha256": version.content_sha256,
        "pdf_sha256": file.pdf_sha256,
    }
    return version


def test_ordinary_release_and_read_only_signoff_comparisons(drafted, signer, renderer, settings):
    settings.TIME_ZONE = "Asia/Kathmandu"
    signer.first_name = 'Zoë "E."'
    signer.last_name = "D'Example"
    signer.save(update_fields=["first_name", "last_name"])
    sign(signer, drafted)
    version = check_issued(drafted, signer)
    signed = version.signoff
    assert json.loads(version.content)["signature"]["signed_at"].endswith("+05:45")
    assert signed.signer_name == signoffs.name_of(signer)
    for column, changed in (
        ("record_id", signed.record_id + 1),
        ("meaning", "reviewed"),
        ("signer_name", "Other Example"),
        ("signer_username", "other-example"),
        ("signer_roles", "Supervisor"),
        ("checksum", "0" * 64),
    ):
        simulated = copy(signed)
        setattr(simulated, column, changed)
        assert signoffs.intact(simulated) is False, column
        assert sql_intact(signed, {column: changed}) is False, column
    assert sql_intact(signed) is True


def previous_source(path):
    return subprocess.check_output(["git", "show", f"f5132ef:{path}"], cwd=ROOT, text=True)


@pytest.fixture
def earlier_writer(monkeypatch):
    """Load the earlier report modules in memory alongside the current Django model registry."""
    package = ModuleType("review_prior_reports")
    package.__path__ = []
    monkeypatch.setitem(sys.modules, package.__name__, package)

    def register(name, module):
        setattr(package, name, module)
        monkeypatch.setitem(sys.modules, f"{package.__name__}.{name}", module)

    def load(name, path):
        module = ModuleType(f"{package.__name__}.{name}")
        module.__package__ = package.__name__
        module.__file__ = str(ROOT / path)
        register(name, module)
        exec(compile(previous_source(path), f"f5132ef:{path}", "exec"), module.__dict__)
        return module

    register("models", models)
    register("stage", stage)
    for name in ("content", "seen", "rules", "render", "selectors", "services"):
        load(name, f"reports/{name}.py")
    package.render.render_document = load("prior_pdf", "core/pdf.py").render_document
    template = engines["django"].from_string(
        previous_source("reports/templates/reports/report.html")
    )
    package.render.render_to_string = lambda name, context: template.render(context)

    def issue(signer, case):
        shown = package.selectors.preview_content(signer, case.pk)
        with signed_in(signer):
            return package.services.sign_out(
                actor=signer, case_id=case.pk, password=PASSWORD, seen=shown.seen
            )

    return issue


def snapshot():
    return {
        model: list(model.objects.order_by("pk").values())
        for model in (Report, ReportVersion, ReportFile, SignOff, AuditEvent, AccessRecord)
    }


def migrate(target):
    MigrationExecutor(connection).migrate([target])


@pytest.fixture
def preexisting_version(earlier_writer, drafted, signer, settings, renderer):
    settings.TIME_ZONE = "Asia/Kathmandu"
    migrate(EARLIER)
    try:
        issued = earlier_writer(signer, drafted)
        before = snapshot()
    finally:
        migrate(AGREEMENT)
    return issued, before


def test_forward_and_refused_reverse_keep_issued_rows_and_bytes(
    preexisting_version, drafted, signer
):
    issued, before = preexisting_version
    assert snapshot() == before
    assert check_issued(drafted, signer).pk == issued.pk
    with pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0004"):
        migrate(EARLIER)
    assert AGREEMENT in MigrationRecorder(connection).applied_migrations()
    assert snapshot() == before
    assert check_issued(drafted, signer).pk == issued.pk


def test_earlier_writer_can_sign_during_schema_rollout(earlier_writer, drafted, signer, renderer):
    issued = earlier_writer(signer, drafted)
    assert check_issued(drafted, signer).pk == issued.pk
