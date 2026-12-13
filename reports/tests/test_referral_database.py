"""Direct writers cannot substitute an original or move its correction to another chain."""

import json
from copy import deepcopy
from datetime import timedelta
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, IntegrityError, ProgrammingError, transaction

from accounts.models import User
from core import signoffs
from core.models import AuditEvent, SignOff
from referrals import dispatch, sources
from referrals.tests.test_dispatch import correction, sending
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_sources import SECOND, action, intake
from reports import amendment_fields, calls, content, referrals, selectors, services
from reports.models import AmendmentRevision, ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import sign
from reports.tests.test_amendment_database import raw_document, raw_issue
from reports.tests.test_call_history import recipient as recipient
from reports.tests.test_call_history import recording
from reports.tests.test_database import at_commit, guard, insert_file, insert_version, run
from reports.tests.test_marker_database import signed
from reports.tests.test_marker_issuance import ready as ready
from reports.tests.test_marker_issuance import record
from reports.tests.test_marker_issuance import stain as stain
from reports.tests.test_referral_release import (
    LABEL,
    REVISED,
    SUMMARY,
    correct,
    editing,
    issue,
    save,
)
from reports.tests.test_referral_release import linked as linked
from reports.tests.test_referral_release import place as another_place
from reports.tests.test_referral_release import sent as sent
from reports.tests.test_report_call_log import AFTER
from reports.tests.test_report_call_log import place as place
from reports.tests.test_review_round1_storage import (
    applied,
    archive,
    historical_archive,
    migrate,
    restore_release,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]
MIGRATION = ("reports", "0017_referral_summaries")
PRIOR = ("reports", "0016_join_marker_results_and_named_collection_times")


def raw_summary(user, case, target, choice, *, changes=None, row=None, at=None):
    original = ReportVersion.objects.with_content().get(pk=target.pk)
    sequence = original.report.versions.count() + 1
    body = content.addendum(
        json.loads(original.content), sequence=sequence, text=SUMMARY, referral=choice.projection
    )
    body["addition"].update(changes or {})
    when = at or services._database_clock()
    return insert_version(
        case,
        user,
        report_id=original.report_id,
        document=signed(body, user, when),
        signoff={"meaning": "addendum_signed"},
        at=when,
        row={
            "kind": "addendum",
            "number": body["version"]["number"],
            "sequence": sequence,
            "supplements_id": target.pk,
            **choice.fields(),
            **(row or {}),
        },
    )[0]


def test_the_addendum_needs_exact_links_projection_and_authority(
    linked, supervisor, sent, viewer_signer, signer, drafted, outside
):
    case, first, source = linked
    foreign = sign(signer, drafted)
    second = another_place(supervisor)
    updated = sources.upload(
        **intake(supervisor, sent, SECOND, laboratory_revision_ids=[second.pk, outside.pk])
    )
    revision = dispatch.correct(**correction(supervisor, sent, test="Current test"))
    choice = referrals.for_addendum(viewer_signer, case.pk, updated.pk)
    places = choice.projection["locations"]
    for actor, selected_case, target in (
        (signer, case, first),
        (supervisor, case, first),
        (viewer_signer, drafted, foreign),
    ):
        with pytest.raises(IntegrityError, match="required permissions"), transaction.atomic():
            raw_summary(actor, selected_case, target, choice)
    for row in (
        {"referral_source_id": source.pk},
        {"referral_source_id": None},
        {"referral_dispatch_revision_id": None},
        {"referral_dispatch_revision_id": source.dispatch_revision_id},
        {"referral_source_id": None, "referral_dispatch_revision_id": None},
        {"further_completion_id": 123456},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_summary(viewer_signer, case, first, choice, row=row)
    for changes in (
        {"changes": ["Addendum text"]},
        {"changes": [LABEL, LABEL]},
        {"results": "Not part of a summary"},
        {"text": "   "},
        {"text": "altered\rsummary"},
        {"referral": None},
        {"referral": {}},
        {"referral": choice.projection | {"test": "Other"}},
        {"referral": choice.projection | {"internal": True}},
        {"referral": choice.projection | {"locations": places[::-1]}},
        {"referral": choice.projection | {"locations": places[1:]}},
        {
            "referral": choice.projection
            | {"locations": [places[0] | {"address": "Changed"}, places[1]]}
        },
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_summary(viewer_signer, case, first, choice, changes=changes)
    with pytest.raises(IntegrityError, match="current original"), transaction.atomic():
        raw_summary(
            viewer_signer, case, first, choice, at=revision.recorded_at - timedelta(microseconds=1)
        )
    key = raw_summary(viewer_signer, case, first, choice, at=revision.recorded_at)
    insert_file(key)
    at_commit()
    with pytest.raises(IntegrityError), transaction.atomic():
        ReportVersion.objects.filter(pk=key).update(referral_source_id=source.pk)
    assert ReportVersion.objects.get(pk=key).referral_source_id == updated.pk


def test_direct_issue_cannot_retarget_or_report_a_dispatch_twice(
    linked, sent, supervisor, signer, viewer_signer
):
    case, first, source = linked
    other = addendum(signer, case, first)
    choice = referrals.for_addendum(viewer_signer, case.pk, source.pk)
    with pytest.raises(IntegrityError, match="current send-out target"), transaction.atomic():
        raw_summary(viewer_signer, case, other, choice)
    added = issue(viewer_signer, case, first, source)
    successor = sources.upload(**intake(supervisor, sent, SECOND))
    with pytest.raises(IntegrityError, match="current send-out target"), transaction.atomic():
        raw_summary(viewer_signer, case, added, choice, row={"referral_source_id": successor.pk})
    sources.withdraw(**action(supervisor, sent))
    with pytest.raises(IntegrityError, match="current original"), transaction.atomic():
        raw_summary(viewer_signer, case, added, choice, row={"referral_source_id": successor.pk})
    assert ReportVersion.objects.count() == 3


def test_history_links_check_the_account_in_the_current_reading(linked, sent, viewer_signer):
    case, first, source = linked
    added = issue(viewer_signer, case, first, source)
    User.objects.filter(pk=viewer_signer.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        referrals.status(viewer_signer, case.pk, sent.pk)
    with pytest.raises(PermissionDenied):
        referrals.version_link(viewer_signer, case.pk, added.pk)


def proposal(edit, choice):
    row = AmendmentRevision.objects.values().get(draft_id=edit.draft_id)
    del row["id"]
    return (
        row
        | choice.fields(correction=True)
        | {
            "revision": 2,
            "saved_at": services._database_clock(),
            "changes": [LABEL],
            "amendment_values": {"referral_summary": REVISED},
        }
    )


def test_correction_checks_the_target_identity_flag_labels_and_log(
    linked, viewer_signer, supervisor, sent, outside, slide_case
):
    case, first, source = linked
    added = issue(viewer_signer, case, first, source)
    other = dispatch.send(**sending(supervisor, case, outside, slide_case[1].block))
    unrelated = sources.upload(**intake(supervisor, other))
    page = editing(viewer_signer, case, added)
    prepared = proposal(page, page.referral)
    wrong = editing(viewer_signer, case, first)
    for values in (
        {"has_identity": True},
        {"changes": []},
        {"changes": [LABEL, LABEL]},
        {"changes": [LABEL, "Printed call log"]},
        {"changes": ["Printed call log", LABEL]},
        {"amendment_values": {}},
        {"amendment_values": {"referral_summary": SUMMARY}},
        {"amendment_values": {"referral_summary": False}},
        {"amendment_values": {"referral_summary": ""}},
        {"amendment_values": {"referral_summary": "a" * 10001}},
        {"amendment_values": {"referral_summary": REVISED, "family_name": "Example"}},
        {"amendment_values": {"referral_summary": REVISED, "bogus": "Example"}},
        {"referral_source_id": None},
        {"referral_withdrawal_id": source.pk},
        {
            "referral_source_id": unrelated.pk,
            "referral_dispatch_revision_id": unrelated.dispatch_revision_id,
        },
        {"referral_dispatch_revision_id": unrelated.dispatch_revision_id},
        {"draft_id": wrong.draft_id},
        {"collection_zone": "UTC"},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentRevision.objects.create(**(prepared | values))
    current = AmendmentRevision.objects.create(**prepared)
    assert current.referral_source == source
    with pytest.raises(ProgrammingError, match="Historical records"), transaction.atomic():
        AmendmentRevision.objects.filter(pk=current.pk).update(referral_source_id=None)
    with pytest.raises(IntegrityError), transaction.atomic():
        AmendmentRevision.objects.create(**(prepared | {"revision": 3}))
    sources.withdraw(**action(supervisor, sent))
    with pytest.raises(IntegrityError), transaction.atomic():
        AmendmentRevision.objects.create(
            **(
                prepared
                | {
                    "revision": 3,
                    "saved_at": services._database_clock(),
                    "amendment_values": {"site:A": "Updated example"},
                    "changes": ["Site (A)"],
                    "referral_source_id": None,
                    "referral_dispatch_revision_id": None,
                }
            )
        )


def test_a_summary_can_follow_shared_and_marker_edits_and_precede_a_real_log_change(
    ready, sent, signer, viewer_signer, supervisor, accessioner, recipient, place
):
    case, slide = ready
    item = record(signer, case, slide_id=slide.pk, narrative="First example")
    first = sign(signer, case)
    original = sources.upload(**intake(supervisor, sent))
    added = issue(viewer_signer, case, first, original)
    place(AFTER)
    call = calls.record_call(**recording(accessioner, case, recipient))
    revised = correct(
        viewer_signer,
        case,
        added,
        values=[(f"marker:{item.output}:narrative", "Second example"), ("site:A", "New site")],
        correct_call_log=True,
    )
    body = selectors.version_content(viewer_signer, revised.number)
    assert body["amendment"]["changes"] == [
        "Site (A)",
        f"Marker text ({item.output})",
        LABEL,
        "Printed call log",
    ]
    assert body["parts"][0]["site"] == "New site"
    assert body["markers"][0]["narrative"] == "Second example"
    assert body["amendment"]["referral"]["summary"] == REVISED
    assert body["call_log"]["entries"][0]["message"] == call.message


def correction_body(actor, case, added, head):
    page = editing(actor, case, added)
    source = json.loads(head.source.content)
    target = json.loads(head.draft.target.content)
    fields, _, changes = amendment_fields.correction(
        source,
        head.amendment_values,
        revision=head,
        target=target,
        referral=page.referral,
        referral_required=page.referral_required,
    )
    body = content.amendment(
        target,
        source=source,
        sequence=ReportVersion.objects.count() + 1,
        corrected=fields,
        category={
            "id": head.category_id,
            "revision": head.category_revision,
            "code": head.category_code,
            "name": head.category_name,
        },
        reason=head.reason,
        changes=changes,
    )
    return signed(body, actor, head.saved_at)


def check_copied_integers(document, write):
    """Change one raw token. The signature and checksum must still match the proposed text."""
    for key in ("sequence", "id"):
        altered = deepcopy(document)
        copied = (
            altered["addition"]["original"]
            if "addition" in altered
            else altered["amendment"]["preserved"]
        )
        holder = copied["version"] if key == "sequence" else copied["signature"]["signer"]
        number = holder[key]
        assert type(number) is int
        holder[key] = "example-token"
        text = content.canonical(altered)
        assert text.count('"example-token"') == 1
        for token in (f"{number}.0", f"{number}e0", f'"{number}"'):
            proposed = text.replace('"example-token"', token)
            with pytest.raises(IntegrityError, match="copied version"), transaction.atomic():
                version_id = write(
                    row={"content": proposed, "content_sha256": content.checksum(proposed)}
                )
                insert_file(version_id)
                at_commit()


def test_a_send_out_keeps_the_copied_version_and_signer_as_integers(linked, viewer_signer):
    case, first, source = linked
    choice = referrals.for_addendum(viewer_signer, case.pk, source.pk)
    original = selectors.version_content(viewer_signer, first.number)
    body = content.addendum(original, sequence=2, text=SUMMARY, referral=choice.projection)
    at = services._database_clock()
    write = partial(raw_summary, viewer_signer, case, first, choice, at=at)
    check_copied_integers(signed(body, viewer_signer, at), write)
    version_id = write()
    insert_file(version_id)
    at_commit()
    copied = selectors.version_content(viewer_signer, body["version"]["number"])["addition"]
    assert content.canonical(copied["original"]) == content.canonical(
        {k: original[k] for k in ("version", "signature")}
    )


@pytest.mark.parametrize("carried", [False, True])
def test_a_replacement_keeps_the_copied_version_and_signer_as_integers(
    linked, viewer_signer, signer, carried
):
    case, first, source = linked
    added = issue(viewer_signer, case, first, source)
    if carried:
        revised = correct(viewer_signer, case, added)
        head = saved(signer, case, revised)
        body = raw_document(head, signer, head.saved_at)
    else:
        head = save(viewer_signer, case, added)
        body = correction_body(viewer_signer, case, added, head)
    write = partial(raw_issue, head, head.saved_by, document=body)
    check_copied_integers(body, write)
    version_id = write()
    insert_file(version_id)
    at_commit()
    original = selectors.version_content(viewer_signer, added.number)
    frozen = selectors.version_content(viewer_signer, body["version"]["number"])
    preserved = frozen["amendment"]["preserved"]
    for key in ("version", "signature"):
        assert content.canonical(preserved[key]) == content.canonical(original[key])


def test_only_the_exact_signed_correction_and_attribution_can_replace_this_addition(
    linked, sent, viewer_signer, supervisor
):
    case, first, source = linked
    added = issue(viewer_signer, case, first, source)
    sources.upload(**intake(supervisor, sent, SECOND))
    head = save(viewer_signer, case, added, values=[("site:A", "Another example")])
    valid = correction_body(viewer_signer, case, added, head)
    assert valid["amendment"]["changes"] == ["Site (A)", LABEL]
    for path, value in (
        (("preserved", "text"), REVISED),
        (("preserved", "referral", "test"), "Different"),
        (("preserved", "signature", "signer", "name"), "Different signer"),
        (("referral", "locations"), []),
        (("referral", "summary"), SUMMARY),
        (("referral", "test"), "Different"),
        (("referral", "withdrawn"), True),
        (("referral", "withdrawn"), 0),
        (("referral", "corrected_in"), first.number),
        (("referral", "recorder"), signoffs.name_of(supervisor)),
        (("referral", "recorded_at"), content.iso_instant(added.signed_at)),
        (("referral", "extra"), "Outside information"),
    ):
        invalid = deepcopy(valid)
        row = invalid["amendment"]
        for key in path[:-1]:
            row = row[key]
        row[path[-1]] = value
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_issue(head, viewer_signer, document=invalid)
    for section in ((), ("preserved",)):
        invalid = deepcopy(valid)
        row = invalid["amendment"]
        for key in section:
            row = row[key]
        del row["referral"]
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_issue(head, viewer_signer, document=invalid)
    with pytest.raises(IntegrityError), transaction.atomic():
        raw_issue(head, viewer_signer, document=valid | {"call_log": {"entries": []}})
    key = raw_issue(head, viewer_signer, document=valid)
    insert_file(key)
    at_commit()
    assert ReportVersion.objects.get(pk=key).amendment_revision == head


@pytest.mark.parametrize("changed", ["withdraw", "replace", "test"])
def test_a_direct_writer_must_recheck_the_saved_choice_at_issue(
    linked, sent, viewer_signer, supervisor, changed
):
    case, first, source = linked
    added = issue(viewer_signer, case, first, source)
    head = save(viewer_signer, case, added)
    valid = correction_body(viewer_signer, case, added, head)
    if changed == "withdraw":
        sources.withdraw(**action(supervisor, sent))
    elif changed == "replace":
        sources.upload(**intake(supervisor, sent, SECOND))
    else:
        dispatch.correct(**correction(supervisor, sent, test="Later request"))
    with pytest.raises(IntegrityError), transaction.atomic():
        raw_issue(head, viewer_signer, document=valid)
    assert not ReportVersion.objects.filter(replaces_id=added.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_a_real_reverse_keeps_legacy_history_and_refuses_to_lose_signed_summaries(
    sent, supervisor, viewer_signer, signer
):
    case = sent.case
    first = sign(signer, case)
    ordinary = addendum(signer, case, first)
    target = amendment(signer, case, ordinary)
    original = sources.upload(**intake(supervisor, sent))
    latest = applied()
    before = archive(ReportVersion, ReportFile, SignOff, AmendmentRevision, AuditEvent)
    old = historical_archive(PRIOR, *before)
    pdf = selectors.version_pdf(viewer_signer, target.number)
    with restore_release():
        migrate(PRIOR)
        assert MIGRATION not in applied()
        assert archive(*old) == old
    assert latest == applied() and archive(*before) == before
    assert selectors.version_pdf(viewer_signer, target.number) == pdf
    added = issue(viewer_signer, case, target, original)
    assert selectors.version_content(viewer_signer, added.number)["addition"]["text"] == SUMMARY
    stored = archive(*before)
    with restore_release(), pytest.raises(DatabaseError, match="Refusing to unapply reports.0017"):
        migrate(PRIOR)
    assert latest == applied() and archive(*stored) == stored
    with (
        pytest.raises(DatabaseError, match="Refusing to unapply reports.0017"),
        transaction.atomic(),
    ):
        run(guard(*MIGRATION))
