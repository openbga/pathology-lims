"""The agreement and chronology of issue-specific conversations, outside normal signing."""

import json
from copy import deepcopy
from datetime import timedelta

import pytest
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone

from core import signoffs
from core.models import SignOff
from reports import amendment_fields, amendments, calls, content
from reports.models import PRINTED_CALL_LOG, AmendmentRevision, ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import sign
from reports.tests.test_addendum_database import raw_addendum
from reports.tests.test_addendum_database import raw_document as additional
from reports.tests.test_amendment_database import raw_document as corrected
from reports.tests.test_amendment_database import raw_issue
from reports.tests.test_call_history import recipient as recipient
from reports.tests.test_call_history import recording, voiding
from reports.tests.test_database import at_commit, insert_file, insert_version
from reports.tests.test_report_call_log import AFTER, BEFORE, KINDS, OFF, STEP, opened
from reports.tests.test_report_call_log import place as place
from reports.tests.test_review_round1_storage import (
    applied,
    archive,
    historical_archive,
    migrate,
    restore_release,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]
MIGRATION = ("reports", "0013_report_call_log")
PRIOR = ("reports", "0012_call_history")


def raw_proposal(kind, signer, case):
    """Return the prior, valid body and a writer that signs exactly the supplied document."""
    if kind == "original":

        def issue(document, at):
            return insert_version(case, signer, document=document, at=at)[0]

        return content.build(case.pk), issue
    first = sign(signer, case)
    target = ReportVersion.objects.with_content().get(pk=first.pk)
    if kind == "addendum":

        def issue(document, at):
            return raw_addendum(target, signer, document=document, at=at)

        return additional(target, signer), issue
    head = saved(signer, case, first)

    def issue(document, at):
        return raw_issue(head, signer, document=document, at=at)

    return corrected(head, signer, head.saved_at), issue


@pytest.mark.parametrize("kind", KINDS)
def test_only_the_exact_effective_calls_are_accepted_for_a_new_issue(
    kind, drafted, signer, accessioner, recipient, place, settings
):
    settings.TIME_ZONE = "Asia/Kathmandu"
    place(AFTER)
    previous = calls.record_call(**recording(accessioner, drafted, recipient))
    stale = content.call_log_for(drafted.pk).section
    body, write = raw_proposal(kind, signer, drafted)
    calls.record_call(**recording(accessioner, drafted, recipient, message="Second conversation."))
    last = calls.record_call(
        **recording(accessioner, drafted, recipient, prior=previous, message="Corrected first.")
    )
    section = content.call_log_for(drafted.pk).section
    first, second = section["entries"]

    def issue(chosen, when=last.recorded_at, source=body):
        document = content.signed(
            source, signer_id=signer.pk, signer_name=signoffs.name_of(signer), signed_at=when
        )
        if chosen is not None:
            document["call_log"] = chosen
        else:
            document.pop("call_log", None)
        return write(document, when)

    for wrong in (
        None,
        {},
        stale,
        section | {"placement": BEFORE},
        section | {"sequence": last.sequence},
        section | {"entries": []},
        section | {"entries": [second, first]},
        section | {"entries": [first, second, first]},
        *(
            section | {"entries": [first | change, second]}
            for change in (
                {"recorded_by_name": "Private recorder"},
                {"method": "fax"},
                {"speaker_name": "Other author"},
                {"speaker_name": accessioner.username},
                {"recipient_name": "Another person"},
                {"message": "Changed wording"},
                {"read_back": True},
                {"read_back": 0},
                {"occurred_at": content.local_instant(last.occurred_at + STEP)},
                {"occurred_at": first["occurred_at"].replace("T", " ")},
                {"occurred_at": "2025-02-31T12:00:00.000000+05:45"},
            )
        ),
    ):
        with pytest.raises(IntegrityError) as refused, transaction.atomic():
            issue(wrong)
        assert refused.value.__cause__.diag.constraint_name in (
            "reports_reportversion_log_agrees",
            "reports_same_calls",
        )
    with pytest.raises(IntegrityError, match="latest entry"), transaction.atomic():
        issue(section, last.recorded_at - STEP)
    # Matching the new call section grants no permission to change shared details.
    if kind != "original":
        with pytest.raises(IntegrityError), transaction.atomic():
            altered = deepcopy(body)
            altered["diagnoses"][0]["diagnosis"] = "Unexpected replacement."
            issue(section, source=altered)
    key = issue(section)
    insert_file(key)
    at_commit()
    assert ReportVersion.objects.get(pk=key).signed_at == last.recorded_at


def test_off_and_empty_both_require_omission_and_even_a_void_sets_the_clock(
    signer, drafted, recipient, accessioner, place
):
    place(BEFORE)
    call = calls.record_call(**recording(accessioner, drafted, recipient))
    printed = content.build(drafted.pk)
    place(OFF)
    for bad in (printed, {"call_log": None}):
        with pytest.raises(IntegrityError, match="latest entry"), transaction.atomic():
            insert_version(drafted, signer, at=call.recorded_at, document=bad)
    place(AFTER)
    void = calls.void_call(**voiding(accessioner, call))
    for wrong in (printed, {"call_log": {"placement": AFTER, "entries": []}}):
        with pytest.raises(IntegrityError, match="latest entry"), transaction.atomic():
            insert_version(drafted, signer, at=void.recorded_at, document=wrong)
    with pytest.raises(IntegrityError, match="latest entry"), transaction.atomic():
        insert_version(drafted, signer, at=void.recorded_at - STEP)
    key, _ = insert_version(drafted, signer, at=void.recorded_at)
    insert_file(key)
    at_commit()


def revision_row(head):
    fields = AmendmentRevision.objects.values().get(pk=head.pk)
    del fields["id"]
    return fields | {
        "revision": head.revision + 1,
        "changes": [PRINTED_CALL_LOG],
        "saved_at": timezone.now(),
    }


def corrected_log(head, signer, when, section):
    target = json.loads(head.draft.target.content)
    source = json.loads(head.source.content)
    fields, _, changes = amendment_fields.correction(source, head.amendment_values, revision=head)
    body = content.amendment(
        target,
        source=source,
        sequence=2,
        corrected=fields,
        category={
            "id": head.category_id,
            "revision": head.category_revision,
            "code": head.category_code,
            "name": head.category_name,
        },
        reason=head.reason,
        changes=changes,
        call_log=section,
    )
    return content.signed(
        body, signer_id=signer.pk, signer_name=signoffs.name_of(signer), signed_at=when
    )


def test_sql_rechecks_an_explicit_log_correction_against_its_target_at_save_and_issue(
    signer, drafted, accessioner, recipient, place, settings
):
    place(AFTER)
    call = calls.record_call(**recording(accessioner, drafted, recipient))
    first = sign(signer, drafted)
    opened(signer, drafted, first)
    start = AmendmentRevision.objects.get()
    place(BEFORE)
    settings.TIME_ZONE = "Asia/Kathmandu"
    with pytest.raises(IntegrityError, match="must differ"), transaction.atomic():
        AmendmentRevision.objects.create(**revision_row(start))

    change = calls.record_call(
        **recording(accessioner, drafted, recipient, prior=call, read_back=True)
    )
    proposed = revision_row(start)
    for wrong in (
        {"changes": []},
        {"saved_at": change.recorded_at - STEP},
        {"changes": PRINTED_CALL_LOG},
        {"changes": {"0": PRINTED_CALL_LOG}},
        {"changes": [PRINTED_CALL_LOG, PRINTED_CALL_LOG]},
        {"changes": [PRINTED_CALL_LOG, "Site (A)"], "amendment_values": {"site:A": "New site"}},
        {"has_identity": True},
        {"category_name": "Wrong category"},
        {"reason": " "},
        {"amendment_values": {"call_log": "Free text"}},
        {"collection_zone": "Asia/Kathmandu", "collection_instant": timezone.now()},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentRevision.objects.create(**(proposed | wrong))
    head = AmendmentRevision.objects.create(**proposed)
    assert head.correct_call_log and head.amendment_values == {}
    with pytest.raises(IntegrityError, match="changes nothing"), transaction.atomic():
        AmendmentRevision.objects.create(**revision_row(head))

    # The proposal was real when saved. The new calls now match the original,
    # leaving no change to sign even though placement and local offset differ.
    restored = calls.record_call(**recording(accessioner, drafted, recipient, prior=change))
    section = content.call_log_for(drafted.pk).section
    document = corrected_log(head, signer, restored.recorded_at, section)
    with pytest.raises(IntegrityError, match="must differ"), transaction.atomic():
        raw_issue(head, signer, at=restored.recorded_at, document=document)
    void = calls.void_call(**voiding(accessioner, restored))
    accepted = corrected_log(head, signer, void.recorded_at, None)
    key = raw_issue(head, signer, at=void.recorded_at, document=accepted)
    insert_file(key)
    at_commit()
    assert ReportVersion.objects.get(pk=key).amendment_revision == head


@pytest.mark.django_db(transaction=True)
def test_populated_upgrade_keeps_earlier_issues_and_clock_evidence_then_guards_the_log(
    drafted, signer, place, accessioner, recipient
):
    first = sign(signer, drafted)
    extra = addendum(signer, drafted, first)
    amendment(signer, drafted, first)
    previous_day = (drafted.collected_on - timedelta(days=1)).isoformat()
    head = saved(
        signer, drafted, extra, values=[("collected_on", previous_day), ("collected_time", "08:00")]
    )
    assert head.collection_instant is not None and head.collection_zone
    latest = applied()
    prior = archive(ReportVersion, ReportFile, AmendmentRevision, SignOff)
    historical = historical_archive(PRIOR, *prior)
    with restore_release():
        migrate(PRIOR)
        assert MIGRATION not in applied()
        assert archive(*historical) == historical
    assert latest == applied() and archive(*prior) == prior
    calls.record_call(**recording(accessioner, drafted, recipient))
    place(AFTER)
    preview = amendments.preview_amendment(
        signer, drafted.pk, extra.pk, expected_revision=head.revision
    )
    issued = amendment(signer, drafted, extra, seen=preview.seen)
    assert issued.sequence == 4
    current = archive(*prior)
    with (
        restore_release(),
        pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0013"),
    ):
        migrate(PRIOR)
    assert latest == applied() and archive(*current) == current


@pytest.mark.django_db(transaction=True)
def test_reverse_refuses_a_saved_choice_even_before_its_first_printed_issue(
    drafted, signer, place, accessioner, recipient
):
    first = sign(signer, drafted)
    calls.record_call(**recording(accessioner, drafted, recipient))
    place(BEFORE)
    head = amendments.save_amendment(**opened(signer, drafted, first))
    with (
        restore_release(),
        pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0013"),
    ):
        migrate(PRIOR)
    assert MIGRATION in applied()
    assert AmendmentRevision.objects.get(pk=head.pk).correct_call_log
