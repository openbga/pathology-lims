"""The database rules of reports (migrations 0001 and 0002), with raw SQL: what a signature writes
is kept as signed, and a version or file written by any path must be consistent with its case,
its report's last version, its content and its sign-off. Each rule is tested beside the write
that keeps it. Synthetic data only."""

import hashlib
import json
from datetime import timedelta
from importlib import import_module

import pytest
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent
from reports.models import Report, ReportFile, ReportVersion
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import sign

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.7\n% synthetic test document\n%%EOF\n"
PDF_SHA = hashlib.sha256(PDF).hexdigest()


def run(sql, params=None):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)


def refused(sql, params=None, match=None):
    with pytest.raises(DatabaseError, match=match), transaction.atomic():
        run(sql, params)


@pytest.fixture
def signed(renderer, signer, drafted):
    sign(signer, drafted)
    return ReportVersion.objects.get()


# --- What a signature writes is kept as signed --------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        "content = content",
        "content = '{}'",
        "content_sha256 = repeat('0', 64)",
        "number = number",
        "signed_at = signed_at + interval '1 second'",
        "signed_by_id = signed_by_id",
    ],
)
def test_a_version_is_never_changed(signed, change):
    kept = ReportVersion.objects.with_content().values_list(
        "content", "content_sha256", "number", "signed_at", "signed_by_id"
    )
    before = kept.get()
    refused(f"UPDATE reports_reportversion SET {change}", match="kept as signed")
    assert kept.get() == before


def test_a_version_is_never_deleted(signed):
    refused("DELETE FROM reports_reportfile")  # its file first, which is kept too
    refused("DELETE FROM reports_reportversion", match="kept as signed")
    assert ReportVersion.objects.count() == 1


@pytest.mark.parametrize("change", ["pdf = pdf", "pdf_sha256 = repeat('0', 64)", "size = size"])
def test_a_file_is_never_changed(signed, change):
    refused(f"UPDATE reports_reportfile SET {change}", match="never changed or deleted")


def test_a_file_is_never_deleted(signed):
    refused("DELETE FROM reports_reportfile", match="never changed or deleted")
    assert ReportFile.objects.count() == 1


def test_a_report_is_never_changed_or_deleted(signed, another_case):
    refused("UPDATE reports_report SET case_id = %s", [another_case.pk], match="never changed")
    refused("UPDATE reports_report SET case_id = case_id", match="never changed")
    refused("DELETE FROM reports_report", match="never changed")


def test_one_report_per_case(signed):
    refused("INSERT INTO reports_report (case_id) SELECT case_id FROM reports_report")


# --- A version written by any path --------------------------------------------------------------


def _report(case):
    with connection.cursor() as cursor:
        cursor.execute("INSERT INTO reports_report (case_id) VALUES (%s) RETURNING id", [case.pk])
        return cursor.fetchone()[0]


def _next_id():
    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval(pg_get_serial_sequence('reports_reportversion', 'id'))")
        return cursor.fetchone()[0]


def insert_version(case, signer, *, report_id=None, row=None, signoff=None, facts=None):
    """Insert a version of `case`'s report with raw SQL, consistent unless `row` (columns),
    `signoff` (the sign-off's own fields) or `facts` (its signed facts) say otherwise. Returns
    (version id, report id)."""
    report_id = _report(case) if report_id is None else report_id
    version_id = _next_id()
    content = json.dumps({"case": case.number}, separators=(",", ":"))
    at = timezone.now() - timedelta(seconds=5)
    columns = {
        "id": version_id,
        "report_id": report_id,
        "sequence": 1,
        "number": f"{case.number}-R1",
        "kind": "original",
        "content": content,
        "content_sha256": hashlib.sha256(content.encode()).hexdigest(),
        "signed_by_id": signer.pk,
        "signed_at": at,
        **(row or {}),
    }
    named = {
        "case": case.number,
        "version": columns["number"],
        "content_sha256": columns["content_sha256"],
        "pdf_sha256": PDF_SHA,
        **(facts or {}),
    }
    sign_off = signoffs.sign(
        signer=(signoff or {}).get("signer", signer),
        meaning=(signoff or {}).get("meaning", "signed_out"),
        record_type=(signoff or {}).get("record_type", "reports.reportversion"),
        record_id=(signoff or {}).get("record_id", version_id),
        facts=named,
        signed_at=(signoff or {}).get("signed_at", at),
    )
    columns["signoff_id"] = sign_off.pk
    names = ", ".join(columns)
    marks = ", ".join(["%s"] * len(columns))
    run(f"INSERT INTO reports_reportversion ({names}) VALUES ({marks})", list(columns.values()))
    return version_id, report_id


def version_refused(match, *args, **kwargs):
    with pytest.raises(DatabaseError, match=match), transaction.atomic():
        insert_version(*args, **kwargs)
    assert not ReportVersion.objects.exists()


def test_a_consistent_version_is_accepted(another_case, signer):
    version_id, _report_id = insert_version(another_case, signer)
    assert ReportVersion.objects.get().pk == version_id


@pytest.mark.parametrize(
    "number",
    ["S26-999999-R1", "{case}-R2", "{case}-R01", "{case}-r1", "{case}R1", "{case}-R1 "],
)
def test_the_number_follows_the_case_number(another_case, signer, number):
    number = number.format(case=another_case.number)
    version_refused(
        "number", another_case, signer, row={"number": number}, facts={"version": number}
    )


def test_the_first_version_is_sequence_one(another_case, signer):
    second = f"{another_case.number}-R2"
    version_refused(
        "follows the report's last version",
        another_case,
        signer,
        row={"sequence": 2, "number": second},
        facts={"version": second},
    )


def _second(case, signer, report_id, sequence, **row):
    number = f"{case.number}-R{sequence}"
    return insert_version(
        case,
        signer,
        report_id=report_id,
        row={"sequence": sequence, "number": number, **row},
        facts={"version": number},
    )


def test_a_version_follows_the_last_one(another_case, signer):
    _version, report_id = insert_version(another_case, signer)
    for sequence in (1, 3):
        with pytest.raises(DatabaseError, match="follows|report_version_once|unique"):
            with transaction.atomic():
                _second(another_case, signer, report_id, sequence)
    assert ReportVersion.objects.count() == 1


def test_only_the_first_version_is_the_original(another_case, signer):
    _version, report_id = insert_version(another_case, signer)
    with pytest.raises(DatabaseError, match="report_version_original_first"):
        with transaction.atomic():
            _second(another_case, signer, report_id, 2)
    assert ReportVersion.objects.count() == 1


@pytest.mark.parametrize("kind", ["addendum", "amendment", "preliminary", ""])
def test_a_kind_this_release_does_not_sign_is_refused(another_case, signer, kind):
    version_refused(
        "sign-off that signed it|report_version_kind", another_case, signer, row={"kind": kind}
    )


def test_the_checksum_is_the_contents(another_case, signer):
    version_refused(
        "checksum is the SHA-256",
        another_case,
        signer,
        row={"content_sha256": "0" * 64},
        facts={"content_sha256": "0" * 64},
    )


@pytest.mark.parametrize("content", ["not json", "[1, 2]", '"text"', "null"])
def test_the_content_is_a_json_document(another_case, signer, content):
    sha = hashlib.sha256(content.encode()).hexdigest()
    version_refused(
        "JSON document",
        another_case,
        signer,
        row={"content": content, "content_sha256": sha},
        facts={"content_sha256": sha},
    )


@pytest.mark.parametrize("sha", ["A" * 64, "0" * 63, "g" * 64])
def test_a_checksum_is_sha256_hex(another_case, signer, sha):
    version_refused(
        "report_version_content_sha256|checksum",
        another_case,
        signer,
        row={"content_sha256": sha},
        facts={"content_sha256": sha},
    )


@pytest.mark.parametrize(
    "signoff",
    [
        {"record_type": "cases.case"},
        {"record_id": 1},
        {"meaning": "approved"},
        {"signed_at": timezone.now() - timedelta(days=1)},
    ],
    ids=["record type", "record", "meaning", "time"],
)
def test_the_sign_off_signed_this_version(another_case, signer, signoff):
    version_refused("sign-off that signed it", another_case, signer, signoff=signoff)


def test_the_sign_off_is_the_signers(another_case, signer, supervisor):
    version_refused("sign-off that signed it", another_case, signer, signoff={"signer": supervisor})


@pytest.mark.parametrize(
    "facts",
    [{"case": "S26-999999"}, {"version": "S26-999999-R1"}, {"content_sha256": "0" * 64}],
    ids=["case", "version", "checksum"],
)
def test_the_sign_off_names_the_case_number_and_checksum(another_case, signer, facts):
    version_refused("names its case, number and checksum", another_case, signer, facts=facts)


# --- A file written by any path -----------------------------------------------------------------


def insert_file(version_id, *, pdf=PDF, sha=PDF_SHA, size=None):
    run(
        "INSERT INTO reports_reportfile (version_id, pdf, pdf_sha256, size) "
        "VALUES (%s, %s, %s, %s)",
        [version_id, pdf, sha, len(pdf) if size is None else size],
    )


def file_refused(match, version_id, **kwargs):
    with pytest.raises(DatabaseError, match=match), transaction.atomic():
        insert_file(version_id, **kwargs)
    assert not ReportFile.objects.exists()


@pytest.fixture
def raw(another_case, signer):
    return insert_version(another_case, signer)[0]


def test_a_consistent_file_is_accepted(raw):
    insert_file(raw)
    assert ReportFile.objects.get().pdf_sha256 == PDF_SHA


def test_a_files_checksum_is_its_bytes(raw):
    file_refused("checksum is the SHA-256", raw, sha="0" * 64)


def test_a_files_size_is_its_length(raw):
    file_refused("size is its PDF", raw, size=len(PDF) + 1)


def test_a_file_is_a_pdf(another_case, signer):
    other = b"<html>not a PDF</html>"
    version_id, _ = insert_version(
        another_case, signer, facts={"pdf_sha256": hashlib.sha256(other).hexdigest()}
    )
    file_refused("is a PDF", version_id, pdf=other, sha=hashlib.sha256(other).hexdigest())


def test_a_file_is_the_one_its_sign_off_names(raw):
    other = PDF + b"% another\n"
    file_refused("sign-off names", raw, pdf=other, sha=hashlib.sha256(other).hexdigest())


def test_one_file_per_version(raw):
    insert_file(raw)
    with pytest.raises(DatabaseError), transaction.atomic():
        insert_file(raw)


# --- Unapplying the migrations ------------------------------------------------------------------

MIGRATIONS = ["0001_initial", "0002_report_database_rules"]


def guard(app, name):
    return import_module(f"{app}.migrations.{name}").Migration.operations[-1].reverse_sql


@pytest.mark.parametrize("migration", MIGRATIONS)
def test_unapplying_is_refused_while_a_version_is_recorded(signed, migration):
    with pytest.raises(DatabaseError, match=f"Refusing to unapply reports.{migration[:4]}"):
        with transaction.atomic():
            run(guard("reports", migration))
    assert ReportVersion.objects.exists()


@pytest.mark.parametrize("migration", MIGRATIONS)
def test_unapplying_is_refused_while_an_audit_event_of_a_version_is_recorded(signer, migration):
    AuditEvent.objects.create(
        actor=signer, action="report.signed_out", object_type="reports.reportversion", object_id="1"
    )
    with pytest.raises(DatabaseError, match=f"Refusing to unapply reports.{migration[:4]}"):
        with transaction.atomic():
            run(guard("reports", migration))


@pytest.mark.parametrize("migration", MIGRATIONS)
def test_unapplying_passes_with_nothing_recorded(db, migration):
    with transaction.atomic():
        run(guard("reports", migration))


def test_unapplying_the_meaning_is_refused_while_a_sign_out_is_recorded(signed):
    with pytest.raises(DatabaseError, match="Refusing to unapply core.0005"):
        with transaction.atomic():
            run(guard("core", "0005_signed_out_meaning"))


def test_unapplying_the_meaning_passes_without_a_sign_out(signer):
    with transaction.atomic():
        signoffs.sign(
            signer=signer, meaning="approved", record_type="example.record", record_id=1, facts={}
        )
    with transaction.atomic():
        run(guard("core", "0005_signed_out_meaning"))


def test_a_report_row_alone_is_kept_too(another_case):
    report_id = _report(another_case)
    assert Report.objects.get().pk == report_id
    refused("DELETE FROM reports_report", match="never changed")
