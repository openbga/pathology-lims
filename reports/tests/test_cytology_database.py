"""Raw writers must keep the same ready case, signed review and amendment history."""

from copy import deepcopy
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone

from cases.tests.issued import cancel_case
from core import signoffs
from core.models import AuditEvent, SignOff
from cytology.models import PartRecord, Screening
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from cytology.tests.screen_helpers import block, details, direct, screen
from cytology.workflow import has_workflow
from histology.models import Block, Slide
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import cut, done, reject
from referrals import dispatch, returns
from referrals.tests.test_dispatch import inside as inside
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_dispatch import scanning, sending
from reports import content, cytology, selectors, services
from reports.models import AmendmentRevision, ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import nothing_signed, sign
from reports.tests.gynecology_helpers import before_remote_sites
from reports.tests.test_addendum_database import raw_addendum
from reports.tests.test_addendum_database import raw_document as added
from reports.tests.test_amendment_database import raw_document as replaced
from reports.tests.test_amendment_database import raw_issue
from reports.tests.test_cytology_release import FIRST, REASON, REVISED, diagnose
from reports.tests.test_cytology_release import ready as ready
from reports.tests.test_database import at_commit, guard, insert_file, insert_version, run
from reports.tests.test_review_round1_storage import applied, archive, migrate, restore_release
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.services import assign_case
from signout.tests.conftest import gross_all

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

MIGRATION = ("reports", "0018_cytology_review")
PRIOR = ("reports", "0017_referral_summaries")
STEP = timedelta(microseconds=1)


def original_body(case, actor, at):
    return content.signed(
        content.build(case.pk),
        signer_id=actor.pk,
        signer_name=signoffs.name_of(actor),
        signed_at=at,
    )


def changed(document, path, value):
    result = deepcopy(document)
    row = result
    for key in path[:-1]:
        row = row[key]
    row[path[-1]] = value
    return result


def test_a_matching_signoff_does_not_prove_a_review(ready, signer, viewer_signer):
    at = timezone.now()
    valid = original_body(ready, signer, at)
    section = valid["cytology"]
    parts = section["parts"]
    part = ("cytology", "parts", 0)
    prep = (*part, "preparations")
    review = ("cytology", "review")
    for path, value in (
        (("cytology",), None),
        (("cytology", "format"), "pl.cytology/2"),
        (("cytology", "parts"), []),
        (("cytology", "parts"), list(reversed(parts))),
        (("cytology", "parts"), [parts[0]] * 2),
        (("parts", 0, "site"), "Incorrect source"),
        (("parts", 0, "rejected"), True),
        (("diagnoses", 0, "parts"), ["A"]),
        (("diagnoses",), []),
        (("notes",), "Private text"),
        ((*part, "designator"), "B"),
        ((*part, "adequacy"), 1),
        ((*part, "adequacy"), REVISED),
        ((*part, "volume"), "0.70"),
        ((*part, "corrected_in"), "Example"),
        (prep, []),
        ((*prep, 0, "code"), "A-21"),
        ((*prep, 0, "kind"), "Cell block"),
        ((*prep, 0, "slides"), ["A-1"]),
        ((*prep, 1, "slides"), ["A1-2"]),
        ((*prep, 1, "slides"), ["A1-3", "A1-2"]),
        ((*prep, 1, "slides"), ["A1-2", "A1-2"]),
        ((*prep, 1, "slides"), [1, 2]),
        ((*prep, 0, "notes"), "Private"),
        (review, None),
        ((*review, "version"), ready.number + "-R2"),
        ((*review, "signed_at"), content.local_instant(at - STEP)),
        ((*review, "signer", "name"), "Someone else"),
        ((*review, "signer", "id"), viewer_signer.pk),
        ((*review, "signer", "id"), str(signer.pk)),
        ((*review, "signer", "id"), float(signer.pk)),
        ((*review, "signer", "id"), True),
        (("version", "sequence"), 1.0),
        (("signature", "signer", "id"), float(signer.pk)),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            insert_version(ready, signer, document=changed(valid, path, value), at=at)
    for owner, key in (
        ((), "cytology"),
        (part, "adequacy"),
        ((*prep, 0), "slides"),
        ((*prep, 1), "code"),
        (review, "signer"),
    ):
        invalid = deepcopy(valid)
        row = invalid
        for step in owner:
            row = row[step]
        del row[key]
        with pytest.raises(IntegrityError), transaction.atomic():
            insert_version(ready, signer, document=invalid, at=at)
    assert nothing_signed()
    key, _ = insert_version(ready, signer, document=valid, at=at)
    insert_file(key)
    at_commit()
    assert selectors.version_content(viewer_signer, valid["version"]["number"]) == valid
    with pytest.raises(IntegrityError, match="closed cytology"), transaction.atomic():
        Slide.objects.filter(block__isnull=True).update(revision=2)
    with pytest.raises(IntegrityError, match="closed cytology"), transaction.atomic():
        Block.objects.update(revision=2)


@pytest.mark.parametrize(
    "change",
    [
        "grant",
        "role",
        "assignment",
        "void",
        "clock",
        "part",
        "direct",
        "block",
        "roster",
        "reject",
        "cancel",
        "hold",
        "sendback",
    ],
)
def test_original_rechecks_live_scope_material_and_chronology(
    change,
    ready,
    screener,
    cyto_parts,
    signer,
    viewer_signer,
    supervisor,
    accessioner,
    histotechnologist,
    he,
    reason,
):
    case = ready
    a, b = cyto_parts
    at = timezone.now()
    body = original_body(case, signer, at)
    if change == "grant":
        signer.user_permissions.clear()
    elif change == "role":
        signer.groups.clear()
    elif change == "assignment":
        assign_case(
            actor=supervisor,
            case_id=case.pk,
            pathologist=viewer_signer.pk,
            seen=case.assignments.get().pk,
            reason=REASON,
        )
    elif change == "void":
        screen(screener, case, action="void", reason=REASON)
    elif change == "clock":
        updated = screen(screener, case, action="correct", notes="New note.", reason=REASON)
        assert updated.recorded_at > at
    elif change == "part":
        details(screener, a, REVISED, REASON)
    elif change == "direct":
        direct(screener, b, he)
    elif change == "block":
        block(screener, b)
    elif change == "roster":
        done(histotechnologist, case, *cut(histotechnologist, case, Block.objects.get()))
    elif change == "reject":
        reject(
            histotechnologist,
            case,
            Slide.objects.get(part=b),
            to_cut_again=False,
        )
    elif change == "cancel":
        cancel_case(actor=accessioner, case_id=case.pk, reason=REASON)
    elif change == "hold":
        raised(accessioner, case, reason)
    else:
        from histology.checking import handoffs, send_back

        send_back(actor=signer, case_id=case.pk, seen_handoffs=handoffs(case.pk), reason=REASON)
    if change != "clock":
        at = timezone.now()
        body["signature"]["signed_at"] = body["cytology"]["review"]["signed_at"] = (
            content.local_instant(at)
        )
    with pytest.raises(IntegrityError) as refused, transaction.atomic():
        insert_version(case, signer, at=at, document=body)
    assert refused.value.__cause__.diag.constraint_name == (
        "requisitions_holds_resolved"
        if change == "hold"
        else "reports_reportversion_reviewed_cytology"
    )
    assert nothing_signed()


def test_original_cannot_predate_material_dispatch_return_or_a_resolved_hold(
    ready, signer, supervisor, outside, inside, accessioner, reason, monkeypatch
):
    def refused(at):
        document = original_body(ready, signer, at)
        with pytest.raises(IntegrityError) as failure, transaction.atomic():
            key, _ = insert_version(ready, signer, at=at, document=document)
            insert_file(key)
            at_commit()
        assert (
            failure.value.__cause__.diag.constraint_name
            == "reports_reportversion_reviewed_cytology"
        )

    before = timezone.now()
    request = dispatch.send(**sending(supervisor, ready, outside, Block.objects.get()))
    refused(before)
    before = timezone.now()
    returns.scan(**scanning(supervisor, request, inside))
    refused(before)
    issue = raised(accessioner, ready, reason)
    before = timezone.now()
    decided(accessioner, issue)
    refused(before)
    with monkeypatch.context() as patch:
        patch.setattr(services, "_database_clock", lambda: before)
        with pytest.raises(ValidationError) as failure:
            sign(signer, ready)
        assert failure.value.code == "clock"
    assert nothing_signed()
    assert sign(signer, ready).sequence == 1


def test_corrections_validate_the_exact_selector_value_label_and_author(
    ready, signer, viewer_signer
):
    issue = sign(signer, ready)
    head = saved(signer, ready, issue, values=[("adequacy:A", REVISED)])
    row = AmendmentRevision.objects.values().get(pk=head.pk)
    del row["id"]
    row.update(revision=3, reason=REASON)
    for key, value in (
        ("adequacy:B", "Another part"),
        ("adequacy:C", "No such part"),
        ("adequacy:0", "By index"),
        ("adequacy:A", None),
        ("adequacy:A", 1),
        ("adequacy:A", True),
        ("adequacy:A", []),
        ("adequacy:A", ""),
        ("adequacy:A", FIRST),
        ("adequacy:A", "a" * 2001),
        ("adequacy:A", "New\rtext"),
        ("adequacy:A", " "),
        ("adequacy:A", " Leading space"),
        ("review:A", REVISED),
        ("slides:A", REVISED),
        ("recorder:A", REVISED),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentRevision.objects.create(**(row | {"amendment_values": {key: value}}))
    for changes in ([], ["Adequacy (B)"], ["Adequacy (A)"] * 2):
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentRevision.objects.create(**(row | {"changes": changes}))
    valid = replaced(head, signer, head.saved_at)
    row_path = ("cytology", "parts", 0)
    for path, value in (
        ((*row_path, "corrected_in"), issue.number),
        ((*row_path, "recorder"), signoffs.name_of(viewer_signer)),
        ((*row_path, "recorded_at"), content.iso_instant(issue.signed_at)),
        ((*row_path, "adequacy"), FIRST),
        ((*row_path, "preparations"), []),
        (("cytology", "parts", 1, "corrected_in"), valid["version"]["number"]),
        (("cytology", "review", "signer", "id"), float(signer.pk)),
        (("cytology", "review", "signed_at"), content.iso_instant(head.saved_at)),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_issue(head, signer, document=changed(valid, path, value))
    signer.user_permissions.clear()
    with pytest.raises(IntegrityError, match="permission"), transaction.atomic():
        AmendmentRevision.objects.create(**row)
    with pytest.raises(IntegrityError, match="permission"), transaction.atomic():
        raw_issue(head, signer, document=valid)
    assert AmendmentRevision.objects.count() == 2 and ReportVersion.objects.count() == 1


def test_later_issues_cannot_restamp_review_or_hide_a_missing_nested_key(
    ready, signer, viewer_signer
):
    issue = sign(signer, ready)
    target = ReportVersion.objects.with_content().get(pk=issue.pk)
    document = added(target, viewer_signer)
    for path, value in (
        (("cytology", "review", "signer", "id"), viewer_signer.pk),
        (("cytology", "review", "signer", "id"), float(signer.pk)),
        (("cytology", "review", "version"), document["version"]["number"]),
        (("cytology", "parts", 0, "adequacy"), REVISED),
        (("cytology", "parts", 0, "corrected_in"), issue.number),
        (("addition", "original", "signature", "signer", "id"), float(signer.pk)),
        (("addition", "original", "version", "sequence"), 1.0),
        (("addition", "cytology"), document["cytology"]),
    ):
        invalid = changed(document, path, value)
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_addendum(target, viewer_signer, document=invalid)
    incomplete = deepcopy(document)
    del incomplete["cytology"]["parts"][0]["preparations"][0]["slides"]
    with pytest.raises(IntegrityError), transaction.atomic():
        raw_addendum(target, viewer_signer, document=incomplete)
    version = raw_addendum(target, viewer_signer, document=document)
    insert_file(version)
    at_commit()
    target = ReportVersion.objects.get(pk=version)
    for invalid in (
        incomplete,
        changed(document, ("cytology", "review", "signer", "id"), float(signer.pk)),
        changed(document, ("cytology", "parts", 0, "corrected_in"), issue.number),
    ):
        with pytest.raises(ValueError):
            cytology.check_document(invalid, target, workflow=True)


def test_no_section_or_amendment_keys_off_the_workflow(drafted, signer):
    at = timezone.now()
    for extra in ({}, None, {"format": cytology.FORMAT}):
        with pytest.raises(IntegrityError, match="workflow"), transaction.atomic():
            insert_version(drafted, signer, at=at, document={"cytology": extra})
    first = sign(signer, drafted)
    with pytest.raises(ValidationError):
        saved(signer, drafted, first, values=[("adequacy:A", FIRST)])
    head = saved(signer, drafted, first)
    row = AmendmentRevision.objects.values().get(pk=head.pk)
    del row["id"]
    row.update(revision=3, changes=["Adequacy (A)"], amendment_values={"adequacy:A": REVISED})
    with pytest.raises(IntegrityError), transaction.atomic():
        AmendmentRevision.objects.create(**row)


@pytest.mark.django_db(transaction=True)
def test_migration_replays_legacy_cases_and_keeps_every_signed_review(
    drafted,
    signer,
    viewer_signer,
    accessioner,
    accession_args,
    nongyn,
    assistant,
    supervisor,
    screener,
    histotechnologist,
    he,
):
    first = sign(signer, drafted)
    previous = amendment(signer, drafted, addendum(signer, drafted, first))
    kept = archive(ReportVersion, ReportFile, SignOff, AmendmentRevision)
    pdf = selectors.version_pdf(viewer_signer, previous.number)
    latest = applied()
    args = accession_args(case_type=nongyn)
    with restore_release():
        migrate(("cytology", None))
        assert PRIOR in applied() and MIGRATION not in applied()
        legacy = accession_case(actor=accessioner, **args)
        with before_remote_sites():
            assert archive(*kept) == kept
    assert latest == applied() and archive(*kept) == kept
    assert selectors.version_pdf(viewer_signer, previous.number) == pdf
    assert not has_workflow(legacy.pk)
    gross_all(assistant, legacy)
    diagnose(legacy, signer, supervisor)
    old = sign(signer, legacy)
    assert "cytology" not in selectors.version_content(viewer_signer, old.number)
    later = addendum(signer, legacy, old)
    assert "cytology" not in selectors.version_content(viewer_signer, later.number)
    current = accession_case(actor=accessioner, **args)
    assert has_workflow(current.pk)
    part = current.parts.get()
    details(screener, part, FIRST)
    done(histotechnologist, current, direct(screener, part, he))
    screen(screener, current)
    diagnose(current, signer, supervisor)
    issue = sign(signer, current)
    assert selectors.version_content(viewer_signer, issue.number)["cytology"]["parts"]
    history = archive(*kept, PartRecord, Screening, AuditEvent)
    with restore_release(), pytest.raises(DatabaseError, match="Refusing to unapply reports.0018"):
        migrate(PRIOR)
    assert latest == applied() and archive(*history) == history
    with (
        pytest.raises(DatabaseError, match="Refusing to unapply reports.0018"),
        transaction.atomic(),
    ):
        run(guard(*MIGRATION))
