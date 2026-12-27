"""The database rules of reports (migrations 0001 to 0004), with raw SQL: what a signature writes
is kept as signed; a version or file written by any path must be consistent with its case, its
report's last version, its content and its sign-off, and follow its case's history in time; a
report, a version and a sign-off of one are written together; and a signed-out case's drafts are
kept as signed. Each rule is tested beside the write that keeps it. Each test's raw rows are rolled
back before Django checks the deferred rules at its end. Synthetic data only."""

import hashlib
import json
from datetime import timedelta
from importlib import import_module

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import F
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent
from reports.models import Report, ReportFile, ReportVersion
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import part_ids, sign
from signout import diagnosis
from signout.diagnosis import save_diagnosis
from signout.models import Diagnosis, DiagnosisPart, DiagnosisRevision

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.7\n% synthetic test document\n%%EOF\n"
PDF_SHA = hashlib.sha256(PDF).hexdigest()


def run(sql, params=None):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)


def refused(sql, params=None, match=None):
    with pytest.raises(DatabaseError, match=match), transaction.atomic():
        run(sql, params)


@pytest.fixture(autouse=True)
def rolled_back(db):
    """Undo the test's rows before the test case's own teardown checks every deferred rule (SET
    CONSTRAINTS ALL IMMEDIATE): a test that leaves a version without its file on purpose would
    otherwise fail there. The deferred rules are checked by name where a test asks (`at_commit`)."""
    point = transaction.savepoint()
    yield
    transaction.savepoint_rollback(point)


def at_commit(*rules):
    """Check the named deferred rules now, as a commit would (all of them by default)."""
    run(f"SET CONSTRAINTS {', '.join(rules) or 'ALL'} IMMEDIATE")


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


def document_of(case, signer, *, number, sequence=1, kind="original", at):
    """The least content a version of `case` is written with (reports 0004): its format, its
    version, its case's and patient's numbers and its signature."""
    return {
        "format": "pl.report/1",
        "version": {"number": number, "sequence": sequence, "kind": kind},
        "case": {
            "number": case.number,
            "received_at": case.received_at.isoformat(timespec="microseconds"),
        },
        "patient": {"number": case.patient.number},
        "signature": {
            "meaning": "Signed out",
            "signer": {"id": signer.pk, "name": signoffs.name_of(signer)},
            "signed_at": at.isoformat(timespec="microseconds"),
        },
    }


def insert_version(
    case, signer, *, report_id=None, row=None, signoff=None, facts=None, at=None, document=None
):
    """Insert a version of `case`'s report with raw SQL, consistent unless `row` (columns),
    `signoff` (the sign-off's own fields), `facts` (its signed facts) or `document` (a change of
    the content's keys) say otherwise, signed `at` (five seconds ago by default). Returns (version
    id, report id)."""
    report_id = _report(case) if report_id is None else report_id
    version_id = _next_id()
    at = timezone.now() - timedelta(seconds=5) if at is None else at
    number = (row or {}).get("number", f"{case.number}-R1")
    sequence = (row or {}).get("sequence", 1)
    kind = (row or {}).get("kind", "original")
    content = json.dumps(
        {
            **document_of(case, signer, number=number, sequence=sequence, kind=kind, at=at),
            **(document or {}),
        },
        separators=(",", ":"),
        sort_keys=True,
    )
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
    insert_file(version_id)
    at_commit()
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

MIGRATIONS = [
    "0001_initial",
    "0002_report_database_rules",
    "0003_report_history_rules",
    "0004_release_agreement",
]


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
    with pytest.raises(DatabaseError, match="Refusing to unapply core.0006"):
        with transaction.atomic():
            run(guard("core", "0006_signed_out_meaning"))


def test_unapplying_the_meaning_passes_without_a_sign_out(signer):
    with transaction.atomic():
        signoffs.sign(
            signer=signer, meaning="approved", record_type="example.record", record_id=1, facts={}
        )
    with transaction.atomic():
        run(guard("core", "0006_signed_out_meaning"))


def test_a_report_row_alone_is_kept_too(another_case):
    report_id = _report(another_case)
    assert Report.objects.get().pk == report_id
    refused("DELETE FROM reports_report", match="never changed")


# --- A version follows its case's history in time (0003) ----------------------------------------


def drafted_at(monkeypatch, signer, case, moment):
    """Draft a diagnosis of every part of `case`, with the database's clock pinned at `moment`
    (signout.diagnosis reads it once per change)."""
    with monkeypatch.context() as pinned:
        pinned.setattr(diagnosis, "_database_clock", lambda: moment)
        save_diagnosis(actor=signer, case_id=case.pk, parts=part_ids(case), text="Benign.")
    return moment


def accepted(case, signer, at):
    version_id, _report_id = insert_version(case, signer, at=at)
    insert_file(version_id)
    at_commit()
    return ReportVersion.objects.get(pk=version_id)


def test_a_version_signed_before_its_cases_latest_draft_change_is_refused(
    assigned, signer, monkeypatch
):
    latest = drafted_at(monkeypatch, signer, assigned, timezone.now() - timedelta(minutes=1))
    version_refused(
        "times never go backwards", assigned, signer, at=latest - timedelta(microseconds=1)
    )


def test_a_version_tied_with_its_cases_latest_draft_change_is_accepted(
    assigned, signer, monkeypatch
):
    latest = drafted_at(monkeypatch, signer, assigned, timezone.now() - timedelta(minutes=1))
    assert accepted(assigned, signer, latest).signed_at == latest


def test_a_version_dated_after_the_databases_clock_is_refused(another_case, signer):
    version_refused("never later", another_case, signer, at=timezone.now() + timedelta(hours=1))


def test_a_clock_set_back_ties_the_latest_change_and_nothing_later(assigned, signer, monkeypatch):
    """The case's latest change is dated ahead of the database's clock (another server's clock, or
    one set back since): a version takes that time, a tie, and not a moment later."""
    ahead = drafted_at(monkeypatch, signer, assigned, timezone.now() + timedelta(hours=1))
    version_refused("never later", assigned, signer, at=ahead + timedelta(microseconds=1))
    assert accepted(assigned, signer, ahead).signed_at == ahead


# --- Written together: checked once the transaction is written (0003) ---------------------------


def commit_refused(match, *rules):
    with pytest.raises(IntegrityError, match=match), transaction.atomic():
        at_commit(*rules)


def test_a_report_is_written_with_its_original_version(another_case):
    _report(another_case)
    commit_refused("written with its original version", "reports_report_has_its_original")


def test_a_version_is_written_with_its_pdf(another_case, signer):
    version_id, _report_id = insert_version(another_case, signer)
    commit_refused("written with its PDF", "reports_reportversion_has_its_file")
    insert_file(version_id)
    at_commit()


@pytest.mark.parametrize(
    "signoff",
    [
        {"record_type": "reports.reportversion", "meaning": "approved"},
        {"record_type": "cases.case", "meaning": "signed_out"},
    ],
    ids=["another sign-off of the version", "signed out, of another record"],
)
def test_a_sign_off_of_a_version_is_the_one_it_was_written_with(another_case, signer, signoff):
    version_id, _report_id = insert_version(another_case, signer)
    insert_file(version_id)
    signoffs.sign(signer=signer, record_id=version_id, facts={}, **signoff)
    commit_refused("the one a report version was written with", "reports_signoff_signs_its_version")


# --- A signed-out case's drafts are kept as signed (0003) ---------------------------------------


def _first(case):
    return Diagnosis.objects.filter(case=case).order_by("pk").first()


def _new_draft(case, signer, now):
    Diagnosis.objects.create(
        case_id=case.pk,
        text="Added after sign-out.",
        created_at=now,
        created_by=signer,
        updated_at=now,
        updated_by=signer,
    )


def _changed(case, signer, now):
    Diagnosis.objects.filter(pk=_first(case).pk).update(
        text="Changed after sign-out.", revision=F("revision") + 1, updated_at=now
    )


def _removed(case, signer, now):
    Diagnosis.objects.filter(pk=_first(case).pk).update(
        removed_at=now,
        removed_by=signer,
        revision=F("revision") + 1,
        updated_at=now,
        updated_by=signer,
    )


def _linked(case, signer, now):
    other = part_ids(case)[1]
    DiagnosisPart.objects.create(diagnosis=_first(case), part_id=other, linked_in=2, linked_at=now)


def _released(case, signer, now):
    DiagnosisPart.objects.filter(diagnosis=_first(case)).update(released_in=2, released_at=now)


def _revised(case, signer, now):
    DiagnosisRevision.objects.create(
        diagnosis=_first(case),
        case_id=case.pk,
        number=2,
        text="Revised after sign-out.",
        parts="A",
        saved_at=now,
        saved_by=signer,
    )


@pytest.mark.parametrize(
    "write",
    [_new_draft, _changed, _removed, _linked, _released, _revised],
    ids=["added", "changed", "removed", "part linked", "part released", "revision"],
)
def test_no_draft_link_or_revision_of_a_signed_out_case_is_written(signed, drafted, signer, write):
    def rows():
        return [
            list(model.objects.filter(**{lookup: drafted.pk}).order_by("pk").values())
            for model, lookup in (
                (Diagnosis, "case_id"),
                (DiagnosisPart, "diagnosis__case_id"),
                (DiagnosisRevision, "case_id"),
            )
        ]

    before = rows()
    with pytest.raises(IntegrityError, match="kept as they were signed"), transaction.atomic():
        write(drafted, signer, timezone.now())
    assert rows() == before


def test_a_draft_change_the_service_let_through_is_refused_as_its_own_refusal(
    signed, drafted, signer, monkeypatch
):
    """The case lock (a closed case takes no work) and signout.diagnosis (past review) refuse a
    signed-out case first; were both checks missed, the database's rule refuses the change and the
    service says it as its ordinary refusal."""
    from django.core.exceptions import ValidationError
    from django.db.models import Q

    from cases import status
    from reports.stage import SIGNED_OUT
    from signout.diagnosis import NOT_OPEN, REFUSED

    draft = Diagnosis.objects.filter(case=drafted).order_by("pk").first()

    def change():
        save_diagnosis(
            actor=signer,
            case_id=drafted.pk,
            parts=list(draft.links.values_list("part_id", flat=True)),
            text="Changed after sign-out.",
            diagnosis_id=draft.pk,
            expected_revision=draft.revision,
        )

    # The ordinary path: refused by the services, past review.
    with pytest.raises(ValidationError) as ordinary:
        change()
    assert ordinary.value.messages == [NOT_OPEN]
    # Bypass only the case lock's closed check for this case. Diagnosis still refuses it.
    closed_cases = status.closed()
    monkeypatch.setattr(status, "closed", lambda: closed_cases & ~Q(pk=drafted.pk))
    with pytest.raises(ValidationError) as past_review:
        change()
    assert past_review.value.messages == [NOT_OPEN]
    # Let the signed-out stage through diagnosis too, so the database's rule refuses the write.
    monkeypatch.setattr(diagnosis, "review_stages", lambda: (SIGNED_OUT,))
    with pytest.raises(ValidationError) as caught:
        change()
    assert caught.value.messages == [REFUSED]
    assert Diagnosis.objects.get(pk=draft.pk).revision == draft.revision


def test_only_a_clinical_case_reports_clinical_results(drafted, signer):
    """A case of another kind waits for its diagnoses, and never gives this section."""
    from reports.selectors import preview_content
    from reports.tests.test_cytology_database import original_body

    assert "clinical" not in preview_content(signer, drafted.pk).content
    at = timezone.now()
    document = {
        **original_body(drafted, signer, at),
        "clinical": {"format": "pl.clinical-results/1", "specimens": []},
    }
    with pytest.raises(IntegrityError, match="Only the report of a clinical case"):
        with transaction.atomic():
            insert_version(drafted, signer, document=document, at=at)
