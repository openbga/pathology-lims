"""A matching signature and checksum cannot replace a result or its attribution."""

import json
from copy import deepcopy

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from catalog import services as setup
from core import signoffs
from core.models import AuditEvent, SignOff
from reports import amendment_fields, amendments, calls, content, selectors, services
from reports.models import PRINTED_CALL_LOG, AmendmentRevision, ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import sign
from reports.tests.further_addenda import RESULTS, TEXT, issue
from reports.tests.test_addendum_database import raw_addendum
from reports.tests.test_amendment_database import raw_issue
from reports.tests.test_amendment_release import opening
from reports.tests.test_call_history import recipient as recipient
from reports.tests.test_call_history import recording
from reports.tests.test_database import at_commit, guard, insert_file, insert_version, run
from reports.tests.test_marker_issuance import (
    REASON,
    REVISED,
    STEP,
    VALUES,
    completed,
    edit,
    ordinary,
    record,
)
from reports.tests.test_marker_issuance import choice as choice
from reports.tests.test_marker_issuance import ready as ready
from reports.tests.test_marker_issuance import stain as stain
from reports.tests.test_report_call_log import AFTER
from reports.tests.test_report_call_log import place as place
from reports.tests.test_review_round1_storage import (
    applied,
    archive,
    historical_archive,
    migrate,
    restore_release,
)
from signout import markers
from signout.models import MarkerResultRevision

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]
MIGRATION = ("reports", "0015_marker_results")
PRIOR = ("reports", "0014_further_completion")


def signed(body, actor, at):
    return content.signed(
        body, signer_id=actor.pk, signer_name=signoffs.name_of(actor), signed_at=at
    )


@pytest.mark.parametrize("addition", [False, True])
def test_only_an_exact_reviewed_projection_can_be_issued(
    signer, ready, slide_case, histotechnologist, choice, stain, addition
):
    case, slide = ready
    if addition:
        target = sign(signer, case)
        original = ReportVersion.objects.with_content().get(pk=target.pk)
        completion = completed(signer, histotechnologist, case, target, stain)
        item = record(
            signer, case, completion_id=completion.pk, choice_revision_id=choice.pk, **VALUES
        )
        body = content.addendum(
            json.loads(original.content),
            sequence=2,
            text=TEXT,
            results=completion.prefix + RESULTS,
            markers=[
                {
                    "part": "A",
                    "output": completion.output,
                    "kind": stain.kind,
                    "code": stain.code,
                    "name": stain.name,
                    "revision": 1,
                    "choice": {
                        "code": choice.code,
                        "name": choice.name,
                        "revision": choice.sequence,
                    },
                    **VALUES,
                    "recorder": item.recorder,
                    "recorded_at": content.iso_instant(item.recorded_at),
                }
            ],
        )

        def write(body, at):
            return raw_addendum(
                original,
                signer,
                row={"further_completion_id": completion.pk},
                document=signed(body, signer, at),
                at=at,
            )
    else:
        other = ordinary(histotechnologist, case, slide_case[1], stain)
        record(signer, case, slide_id=other.pk, narrative="A second synthetic output.")
        item = record(signer, case, slide_id=slide.pk, choice_revision_id=choice.pk, **VALUES)
        body = content.build(case.pk)

        def write(body, at):
            return insert_version(case, signer, document=body, at=at)[0]

    def replace(rows):
        proposed = deepcopy(body)
        owner = proposed["addition"] if addition else proposed
        if rows is None:
            del owner["markers"]
        else:
            owner["markers"] = rows
        return proposed

    section = body["addition"] if addition else body
    first, *others = section["markers"]
    for invalid in (
        None,
        [],
        {},
        [first, first, *others],
        *(
            [first | change, *others]
            for change in (
                {"output": first["output"] + "0"},
                {"part": "B"},
                {"kind": "ish"},
                {"revision": 1.0},
                {"revision": True},
                {"revision": "1"},
                {"choice": first["choice"] | {"revision": 1.0}},
                {"choice": first["choice"] | {"name": "Changed"}},
                {"choice": None},
                {"supplier": "Internal wording"},
                {"recorder": "Other recorder"},
                {"recorded_at": first["recorded_at"].replace("+00:00", "Z")},
                {"narrative": REVISED},
                {"intensity": "0"},
                {"intensity_unit": ""},
                {"proportion": -12.34},
                {"corrected_in": body["version"]["number"]},
            )
        ),
    ):
        with pytest.raises(IntegrityError) as refused, transaction.atomic():
            write(replace(invalid), item.recorded_at)
        assert refused.value.__cause__.diag.constraint_name == "reports_reportversion_markers"
    if addition:
        for key, invalid in (("changes", ["Addendum text", "Further-work results"]), ("extra", [])):
            with pytest.raises(IntegrityError), transaction.atomic():
                write(body | {"addition": section | {key: invalid}}, item.recorded_at)
        with pytest.raises(IntegrityError), transaction.atomic():
            write(body | {"markers": section["markers"]}, item.recorded_at)
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_addendum(
                original,
                signer,
                document=signed(body, signer, item.recorded_at),
                at=item.recorded_at,
            )
    else:
        with pytest.raises(IntegrityError), transaction.atomic():
            write(replace([*others, first]), item.recorded_at)
    with pytest.raises(IntegrityError, match="last marker result"), transaction.atomic():
        write(body, item.recorded_at - STEP)
    key = write(body, item.recorded_at)
    insert_file(key)
    at_commit()
    assert ReportVersion.objects.get(pk=key).signed_at == item.recorded_at


def test_omission_after_withdrawal_still_requires_a_current_clock(ready, signer):
    case, slide = ready
    record(signer, case, slide_id=slide.pk, **VALUES)
    prior = content.build(case.pk)
    void = markers.withdraw_result(**edit(signer, case, slide_id=slide.pk), reason=REASON)
    current = content.build(case.pk)
    assert "markers" not in current
    for invalid in (prior, current | {"markers": []}, current | {"markers": None}):
        with pytest.raises(IntegrityError), transaction.atomic():
            insert_version(case, signer, document=invalid, at=void.recorded_at)
    with pytest.raises(IntegrityError, match="last marker result"), transaction.atomic():
        insert_version(case, signer, document=current, at=void.recorded_at - STEP)
    key, _ = insert_version(case, signer, document=current, at=void.recorded_at)
    insert_file(key)
    at_commit()


def draft_values(actor, case, target):
    amendments.open_amendment(**opening(actor, case, target))
    row = AmendmentRevision.objects.values().get()
    del row["id"]
    return row | {"revision": 2, "saved_at": timezone.now()}


def test_each_proposal_uses_an_exact_output_valid_changes_and_matching_order(
    ready, signer, choice, supervisor
):
    case, slide = ready
    entry = record(signer, case, slide_id=slide.pk, **VALUES)
    target = sign(signer, case)
    setup.update_marker_choice(
        actor=supervisor,
        choice_id=choice.choice_id,
        expected_revision=1,
        reason=REASON,
        is_active=False,
    )
    proposal = draft_values(signer, case, target)
    key = f"marker:{entry.output}:"
    label = f"Marker text ({entry.output})"
    magnitude = f"Marker intensity ({entry.output})"
    for leaf, value, field in (
        ("narrative", "", label),
        ("narrative", VALUES["narrative"], label),
        ("narrative", 1, label),
        ("narrative", "x" * 4001, label),
        ("narrative", " x", label),
        ("recorder", "Replaced recorder", label),
        ("code", "Another", label),
        ("choice", str(choice.pk), f"Marker result ({entry.output})"),
        ("choice", {"code": "X"}, f"Marker result ({entry.output})"),
        ("choice", "Unexpected", f"Marker result ({entry.output})"),
        ("intensity", "", magnitude),
        ("intensity", 0, magnitude),
        ("intensity", "1e-3", magnitude),
        ("intensity", "0.1234567", magnitude),
        ("intensity_unit", "First\nsecond", f"Marker intensity unit ({entry.output})"),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentRevision.objects.create(
                **proposal | {"amendment_values": {key + leaf: value}, "changes": [field]}
            )
    prepared = proposal | {
        "amendment_values": {key + "narrative": REVISED, key + "intensity": "-0.000"},
        "changes": [label, magnitude],
    }
    for wrong in (
        {"changes": [label]},
        {"changes": [magnitude, label]},
        {"changes": [label, magnitude, label]},
        {"amendment_values": {"marker:0:narrative": REVISED}, "changes": [label]},
        {"amendment_values": prepared["amendment_values"] | {"marker:unknown:text": "Added"}},
        {"collection_zone": "UTC"},
        {"has_identity": True},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentRevision.objects.create(**(prepared | wrong))
    saved_row = AmendmentRevision.objects.create(**prepared)
    assert saved_row.changes == [label, magnitude]


def test_raw_amendment_cannot_move_rewrite_or_misattribute_either_result(
    ready, signer, viewer_signer, histotechnologist, stain
):
    case, slide = ready
    entry = record(signer, case, slide_id=slide.pk, **VALUES)
    first = sign(signer, case)
    completion = completed(signer, histotechnologist, case, first, stain)
    record(signer, case, completion_id=completion.pk, narrative="Synthetic addition.")
    additional = issue(signer, case, first, completion.pk)
    head = saved(
        viewer_signer,
        case,
        additional,
        values=[
            (f"marker:{entry.output}:intensity", "0.50"),
            (f"marker:{completion.output}:narrative", REVISED),
        ],
    )
    source = json.loads(head.source.content)
    target = json.loads(head.draft.target.content)
    fields, _, changes = amendment_fields.correction(
        source, head.amendment_values, revision=head, target=target
    )
    body = content.amendment(
        target,
        source=source,
        sequence=3,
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
    valid = signed(body, viewer_signer, head.saved_at)
    for path, changed in (
        (("markers",), source["markers"]),
        (("markers", 0, "corrected_in"), first.number),
        (("markers", 0, "recorder"), signoffs.name_of(signer)),
        (("markers", 0, "revision"), 1.0),
        (("amendment", "markers"), target["addition"]["markers"]),
        (("amendment", "markers", 0, "output"), entry.output),
        (("amendment", "markers", 0, "recorded_at"), content.iso_instant(first.signed_at)),
        (("amendment", "markers", 0, "corrected_in"), first.number),
        (("amendment", "markers", 0, "recorder"), signoffs.name_of(signer)),
        (("amendment", "preserved", "markers"), valid["amendment"]["markers"]),
        (("amendment", "preserved", "markers", 0, "narrative"), REVISED),
        (("amendment", "preserved", "markers", 0, "revision"), 1.0),
    ):
        wrong = deepcopy(valid)
        row = wrong
        for key in path[:-1]:
            row = row[key]
        row[path[-1]] = changed
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_issue(head, viewer_signer, document=wrong)
    for section in [(), ("amendment",), ("amendment", "preserved")]:
        wrong = deepcopy(valid)
        row = wrong
        for key in section:
            row = row[key]
        del row["markers"]
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_issue(head, viewer_signer, document=wrong)
    key = raw_issue(head, viewer_signer, document=valid)
    insert_file(key)
    at_commit()
    assert ReportVersion.objects.get(pk=key).amendment_revision_id == head.pk


def test_marker_labels_must_follow_shared_details_and_precede_a_printed_log(
    ready, signer, accessioner, recipient, place
):
    case, slide = ready
    result = record(signer, case, slide_id=slide.pk, **VALUES)
    first = sign(signer, case)
    place(AFTER)
    calls.record_call(**recording(accessioner, case, recipient))
    label = f"Marker text ({result.output})"
    row = draft_values(signer, case, first) | {
        "amendment_values": {"site:A": "Revised site", f"marker:{result.output}:narrative": REVISED}
    }
    del row["changes"]
    for wrong in (
        ["Site (A)", PRINTED_CALL_LOG, label],
        [label, "Site (A)", PRINTED_CALL_LOG],
        ["Site (A)", label, PRINTED_CALL_LOG, PRINTED_CALL_LOG],
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentRevision.objects.create(**row, changes=wrong)
    AmendmentRevision.objects.create(**row, changes=["Site (A)", label, PRINTED_CALL_LOG])


@pytest.mark.django_db(transaction=True)
def test_legacy_versions_keep_their_bytes_and_the_old_rules_are_restored_then_upgraded(
    signer, viewer_signer, slide_case, stain, histotechnologist
):
    case, _ = slide_case
    first = sign(signer, case)
    addition = addendum(signer, case, first)
    correction = amendment(signer, case, addition)
    draft = amendments.open_amendment(**opening(signer, case, first))
    latest = applied()
    before = archive(ReportVersion, ReportFile, AmendmentRevision, SignOff, AuditEvent)
    historical = historical_archive(PRIOR, *before)
    old = selectors.version_content(viewer_signer, correction.number)
    pdf = selectors.version_pdf(viewer_signer, correction.number)
    with restore_release():
        migrate(PRIOR)
        assert MIGRATION not in applied()
        assert archive(*historical) == historical
        with connection.cursor() as cursor:
            for table in (ReportVersion, AmendmentRevision):
                columns = connection.introspection.get_table_description(
                    cursor, table._meta.db_table
                )
                assert not any(column.name.startswith("referral_") for column in columns)
        # Save and sign using the restored 0013 procedures. A current model would
        # ask 0014 for columns added by 0017, so use the actual historical schema.
        model = next(m for m in historical if m._meta.model_name == "amendmentrevision")
        with transaction.atomic():
            row = model.objects.values().get(draft_id=draft.pk)
            assert "referral_source_id" not in row
            row.update(
                id=None,
                revision=2,
                saved_at=services._database_clock(),
                amendment_values={"site:A": "Another example site"},
                changes=["Site (A)"],
            )
            head = model.objects.create(**row)
            key = raw_issue(head, signer)
            insert_file(key)
            at_commit()
        legacy = archive(*historical)
    assert latest == applied() and archive(*historical) == legacy
    for model, rows in before.items():
        assert archive(model)[model][: len(rows)] == rows
    other = ReportVersion.objects.get(pk=key)
    assert other.referral_source_id is None
    assert selectors.version_content(viewer_signer, other.number)["parts"][0]["site"] == (
        "Another example site"
    )
    assert selectors.version_content(viewer_signer, correction.number) == old
    assert selectors.version_pdf(viewer_signer, correction.number) == pdf
    completion = completed(signer, histotechnologist, case, other, stain)
    record(signer, case, completion_id=completion.pk, **VALUES)
    with (
        restore_release(),
        pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0015"),
    ):
        migrate(PRIOR)
    assert MIGRATION in applied() and MarkerResultRevision.objects.count() == 1
    version = issue(signer, case, other, completion.pk)
    assert selectors.version_content(viewer_signer, version.number)["addition"]["markers"]
    with (
        pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0015"),
        transaction.atomic(),
    ):
        run(guard(*MIGRATION))


def test_an_audit_record_without_a_live_result_prevents_rollback(signer):
    AuditEvent.objects.create(
        actor=signer,
        action="marker.withdrawn",
        object_type="signout.markerresultrevision",
        object_id="1",
    )
    with (
        pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0015"),
        transaction.atomic(),
    ):
        run(guard(*MIGRATION))
