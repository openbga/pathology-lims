"""PostgreSQL agreement for corrections, exercised without the release service."""

import json
from copy import deepcopy
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from core import signoffs
from core.models import AccessRecord, AuditEvent, SignOff
from reports import amendment_fields, amendments, content, services
from reports.models import (
    AmendmentCategory,
    AmendmentCategoryRevision,
    AmendmentDraft,
    AmendmentRevision,
    ReportFile,
    ReportVersion,
)
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, category_for_test, saved
from reports.tests.conftest import sign
from reports.tests.test_amendment_release import opening, review
from reports.tests.test_database import at_commit, guard, insert_file, insert_version, run
from reports.tests.test_review_round1_storage import applied, archive, migrate, restore_release

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

CORE = "0013_amendment_signed"
SCHEMA = "0009_amendments"
RULES = "0010_amendment_rules"


@pytest.fixture
def original(drafted, signer):
    first = sign(signer, drafted)
    return ReportVersion.objects.with_content().get(pk=first.pk)


@pytest.fixture
def revision(original, drafted, signer):
    return saved(signer, drafted, original)


@pytest.mark.parametrize("error", ["label", "duplicate site", "duplicate group", "text"])
def test_legacy_content_cannot_supply_private_or_ambiguous_editor_choices(error, drafted, signer):
    document = content.build(drafted.pk)
    if error == "label":
        document["parts"][0]["designator"] = "Private marker"
        document["diagnoses"][0]["parts"] = ["Private marker"]
    elif error == "duplicate site":
        document["parts"].append(document["parts"][0])
    elif error == "duplicate group":
        document["diagnoses"].append(document["diagnoses"][0])
    else:
        document["diagnoses"][0]["parts"] = "A"
    key, _ = insert_version(drafted, signer, document=document, at=timezone.now())
    insert_file(key)
    at_commit()
    with pytest.raises(ValidationError) as refusal:
        amendments.open_amendment(**opening(signer, drafted, ReportVersion(pk=key)))
    assert refusal.value.code == "damaged" and "Private marker" not in str(refusal.value)
    assert not AmendmentDraft.objects.exists()


def raw_document(head, signer, at):
    target = json.loads(head.draft.target.content)
    source = json.loads(head.source.content)
    corrected, _, changes = amendment_fields.correction(source, head.amendment_values)
    body = content.amendment(
        target,
        source=source,
        sequence=ReportVersion.objects.count() + 1,
        corrected=corrected,
        category={
            "id": head.category_id,
            "revision": head.category_revision,
            "code": head.category_code,
            "name": head.category_name,
        },
        reason=head.reason,
        changes=changes,
    )
    return content.signed(
        body, signer_id=signer.pk, signer_name=signoffs.name_of(signer), signed_at=at
    )


def raw_issue(head, signer, *, row=None, document=None, at=None, meaning="amendment_signed"):
    """Keep the signature, checksum and file consistent except for the fact under test."""
    at = at or head.saved_at
    key = head.draft.target
    document = document or raw_document(head, signer, at)
    return insert_version(
        key.report.case,
        signer,
        report_id=key.report_id,
        row={
            "number": document["version"]["number"],
            "kind": "amendment",
            "sequence": document["version"]["sequence"],
            "replaces_id": key.pk,
            "amendment_revision_id": head.pk,
            **(row or {}),
        },
        signoff={"meaning": meaning},
        document=document,
        at=at,
    )[0]


def test_category_code_and_every_revision_of_the_supervisors_list_are_permanent():
    assert not AmendmentCategory.objects.exists()
    category = category_for_test()
    for change in (
        {"revision": 2},
        {"revision": 4, "name": "New name"},
        {"revision": 2, "code": "WRONG"},
        {"name": "No revision"},
        {"revision": 2, "is_active": False, "code": "CHANGED"},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentCategory.objects.filter(pk=category.pk).update(**change)
    with pytest.raises(IntegrityError), transaction.atomic():
        AmendmentCategory.objects.create(code="OTHER", name=category.name.upper())
    with pytest.raises(IntegrityError), transaction.atomic():
        AmendmentCategoryRevision.objects.create(
            category=category, revision=999, code=category.code, name=category.name, is_active=False
        )
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        run("DELETE FROM reports_amendmentcategory")
    category.name, category.revision = "New wording", 2
    category.save()
    assert list(category.revisions.values_list("revision", "name")) == [
        (1, "Example report detail"),
        (2, "New wording"),
    ]
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        category.revisions.update(name="Changed")


def test_opening_and_first_revision_must_be_one_change(original, signer):
    with pytest.raises(IntegrityError, match="together"), transaction.atomic():
        AmendmentDraft.objects.create(target=original, opened_by=signer, opened_at=timezone.now())
        at_commit("reports_amendment_has_revision")
    for when in (original.signed_at - timedelta(seconds=1), timezone.now() + timedelta(minutes=5)):
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentDraft.objects.create(target=original, opened_by=signer, opened_at=when)
    assert not AmendmentDraft.objects.exists()


def test_revision_rules_check_author_time_category_order_and_exact_source(
    revision, viewer_signer, drafted, signer, original
):
    row = AmendmentRevision.objects.values().get(pk=revision.pk)
    del row["id"]
    next_revision = row | {"revision": 3, "reason": "Another example reason."}
    for change in (
        {"revision": 4},
        {"saved_at": timezone.now() + timedelta(hours=2)},
        {"saved_at": revision.saved_at - timedelta(seconds=1)},
        {"saved_by_id": viewer_signer.pk},
        {"category_name": "Wrong wording"},
        {"category_revision": 100},
        {"category_code": "OTHER"},
        {"source_id": original.pk + 1},
        {"reason": " \t"},
        {"reason": "x" * 2001},
        {"reason": row["reason"]},
        {"has_identity": True},
        {"changes": ["Site (B)"]},
        {"changes": ["Site (A)", "Site (B)"]},
        {"amendment_values": {"gross:A": "Change"}},
        {"amendment_values": {"site:A": ""}},
        {"amendment_values": {"site:A": 4}},
        {"amendment_values": {"site:A": "x" * 201}},
        {"amendment_values": {}},
        {"amendment_values": {"site:A": json.loads(original.content)["parts"][0]["site"]}},
        {"amendment_values": {"family_name": "Example"}, "changes": ["Family name"]},
        {"amendment_values": {"collected_on": "2026-02-29"}, "changes": ["Collection date"]},
        {"amendment_values": {"collected_on": "9999-01-01"}, "changes": ["Collection date"]},
        {"amendment_values": {"collected_time": "24:00"}, "changes": ["Collection time"]},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentRevision.objects.create(**(next_revision | change))
    assert revision.draft.revisions.count() == 2
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        AmendmentRevision.objects.filter(pk=revision.pk).update(reason="Overwrite")
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        run("DELETE FROM reports_amendmentdraft")
    newer = AmendmentRevision.objects.create(**next_revision)
    with pytest.raises(IntegrityError, match="latest revision"), transaction.atomic():
        raw_issue(revision, signer)
    key = raw_issue(newer, signer)
    insert_file(key)
    at_commit()
    assert ReportVersion.objects.get(pk=key).amendment_revision_id == newer.pk
    with pytest.raises(IntegrityError), transaction.atomic():
        AmendmentRevision.objects.create(**(row | {"revision": 4, "saved_at": timezone.now()}))
    assert ReportVersion.objects.count() == 2


def test_signed_content_and_links_agree_with_the_exact_proposal(
    revision, original, signer, viewer_signer
):
    document = raw_document(revision, signer, revision.saved_at)
    for path, value in (
        ("amendment.source", "S26-000222-R2"),
        ("amendment.target", "S26-000222-R1"),
        ("amendment.category.code", "DIFFERENT"),
        ("amendment.category.revision", 1.0),
        ("amendment.category.name", "Other"),
        ("amendment.category.id", "1"),
        ("amendment.changes", []),
        ("amendment.reason", "Other reason"),
        ("amendment.preserved", {}),
        ("amendment.other", "Extra"),
        ("amendment", None),
        ("patient.family_name", "Changed"),
        ("patient.age", None),
        ("patient.identifier", {}),
        ("case.clinical_history", "Other wording"),
        ("case.received_at", None),
        ("laboratory.name", "Changed laboratory"),
        ("addition", {}),
        ("diagnoses", []),
        ("parts.0.site", "Wrong site"),
        ("parts.1.site", "Wrong part"),
        ("parts.0.gross", ""),
        ("signature.extra", "Extra"),
        ("version.sequence", 2.0),
    ):
        body = deepcopy(document)
        child = body
        *parents, field = path.split(".")
        for parent in parents:
            child = child[int(parent) if parent.isdigit() else parent]
        child[field] = value
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_issue(revision, signer, document=body)
    for overrides in (
        {"replaces_id": None},
        {"replaces_id": original.pk + 777},
        {"amendment_revision_id": None},
        {"amendment_revision_id": revision.pk + 777},
        {"supplements_id": original.pk},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_issue(revision, signer, row=overrides)
    with pytest.raises(IntegrityError, match="latest revision"), transaction.atomic():
        raw_issue(revision, viewer_signer)
    with pytest.raises(IntegrityError), transaction.atomic():
        raw_issue(revision, signer, at=revision.saved_at - timedelta(microseconds=1))
    with pytest.raises(IntegrityError, match="sign-off that signed"), transaction.atomic():
        raw_issue(revision, signer, meaning="addendum_signed")
    with pytest.raises(IntegrityError, match="written with its PDF"), transaction.atomic():
        raw_issue(revision, signer)
        at_commit()
    with pytest.raises(IntegrityError, match="one a report version"), transaction.atomic():
        signoffs.sign(
            signer=signer,
            meaning="amendment_signed",
            record_id=1,
            record_type="cases.case",
            facts={},
        )
        at_commit("reports_signoff_signs_its_version")
    assert ReportVersion.objects.count() == SignOff.objects.count() == 1
    key = raw_issue(revision, signer)
    insert_file(key)
    at_commit()
    assert ReportVersion.objects.get(pk=key).signed_at == revision.saved_at


def test_signed_addition_text_and_attribution_always_come_from_the_target(
    original, signer, drafted
):
    second = addendum(signer, drafted, original, text="Additional note", results="Extra result")
    third = amendment(signer, drafted, original)
    head = saved(signer, drafted, second, values=[("site:B", "Example site B")])
    assert head.source_id == third.pk
    for key in ("text", "results", "version", "signature", "target"):
        document = raw_document(head, signer, head.saved_at)
        document["amendment"]["preserved"][key] = "Different"
        with pytest.raises(IntegrityError, match="targeted addition"), transaction.atomic():
            raw_issue(head, signer, document=document)
    with pytest.raises(IntegrityError, match="unreplaced earlier"), transaction.atomic():
        raw_issue(head, signer, row={"replaces_id": original.pk})
    # An addendum to a surviving older supplement may not resurrect the original site.
    wrong = content.addendum(json.loads(original.content), sequence=4, text="Additional text")
    wrong["addition"]["target"] = second.number
    wrong = content.signed(
        wrong, signer_id=signer.pk, signer_name=signoffs.name_of(signer), signed_at=head.saved_at
    )
    with pytest.raises(IntegrityError, match="attribution"), transaction.atomic():
        insert_version(
            drafted,
            signer,
            report_id=original.report_id,
            row={
                "sequence": 4,
                "kind": "addendum",
                "number": wrong["version"]["number"],
                "supplements_id": second.pk,
            },
            document=wrong,
            signoff={"meaning": "addendum_signed"},
            at=head.saved_at,
        )


def test_draft_revision_clock_refuses_backdating_and_accepts_a_tie(
    revision, original, drafted, signer, monkeypatch
):
    shown = review(signer, drafted, original)
    monkeypatch.setattr(
        services, "_database_clock", lambda: revision.saved_at - timedelta(seconds=1)
    )
    with pytest.raises(ValidationError) as early:
        amendment(signer, drafted, original, seen=shown.seen)
    assert early.value.code == "clock"
    assert ReportVersion.objects.count() == 1
    monkeypatch.setattr(services, "_database_clock", lambda: revision.saved_at)
    issue = amendment(signer, drafted, original, seen=shown.seen)
    assert issue.signed_at == revision.saved_at
    for app, name in (("reports", RULES), ("reports", SCHEMA), ("core", CORE)):
        with pytest.raises(DatabaseError, match=f"Refusing to unapply {app}"), transaction.atomic():
            run(guard(app, name))


@pytest.mark.parametrize("history", ["access", "audit"])
def test_reverse_guards_keep_existing_history_even_without_a_current_row(signer, history):
    if history == "access":
        AccessRecord.objects.create(
            account=signer,
            object_type="reports.amendmentdraft",
            object_id="1",
            capacity="laboratory",
            kind="record",
        )
    else:
        AuditEvent.objects.create(
            actor=signer,
            action=amendments.OPENED,
            object_type="reports.reportversion",
            object_id="1",
        )
    for name in (RULES, SCHEMA):
        with (
            pytest.raises(DatabaseError, match="Refusing to unapply reports"),
            transaction.atomic(),
        ):
            run(guard("reports", name))


@pytest.mark.django_db(transaction=True)
def test_populated_upgrade_and_reverse_preserve_older_issues_and_never_drop_drafts(
    original, signer, drafted
):
    addition = addendum(signer, drafted, original)
    latest = applied()
    old = ("reports", "0008_report_addenda")
    baseline = archive(ReportVersion, ReportFile, SignOff, AuditEvent)
    with restore_release():
        migrate(old)
        assert ("reports", RULES) not in applied() and ("reports", SCHEMA) not in applied()
        with connection.cursor() as cursor:
            cursor.execute("SELECT number FROM reports_reportversion ORDER BY sequence")
            assert cursor.fetchall() == [(original.number,), (addition.number,)]
    assert applied() == latest
    assert archive(*baseline) == baseline
    draft = amendments.open_amendment(**opening(signer, drafted, addition))
    with restore_release():
        with pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0010"):
            migrate(old)
        assert ("reports", RULES) in applied()
        assert AmendmentDraft.objects.get() == draft and draft.revisions.count() == 1
    assert applied() == latest
    result = amendment(signer, drafted, addition)
    assert result.sequence == 3


@pytest.mark.django_db(transaction=True)
def test_named_collection_time_upgrades_and_restores_the_existing_field_check(
    original, signer, drafted
):
    def rules():
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT pg_get_functiondef(
                           'reports_corrected_fields(jsonb,jsonb,jsonb,text,timestamptz)'
                           ::regprocedure
                       ),
                       pg_get_functiondef('reports_shared_source(bigint)'::regprocedure),
                       to_regprocedure('reports_local_time(timestamptz, text)') IS NOT NULL"""
            )
            return cursor.fetchone()

    amendment(signer, drafted, original)
    history = archive(ReportVersion, ReportFile, AmendmentRevision, SignOff, AuditEvent)
    latest = applied()
    old = ("reports", "0011_amendment_contacts")
    new = ("reports", "0012_named_collection_time")
    with restore_release():
        migrate(old)
        assert old in applied() and new not in applied()
        previous, shared, installed = rules()
        assert not installed
        migrate(new)
        updated, source, installed = rules()
        assert installed and source == shared
        assert updated == previous.replace(
            "collection_instant AT TIME ZONE (':' || collection_zone)",
            "reports_local_time(collection_instant, collection_zone)",
        )
        migrate(old)
        assert rules() == (previous, shared, False)
    assert applied() == latest
    assert archive(*history) == history
