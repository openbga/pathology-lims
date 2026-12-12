"""Review, signatures and corrections for synthetic marker records."""

import json
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from catalog import selectors as catalog
from catalog import services as setup
from core import signoffs
from core.concurrency import one_reading, reading_account
from core.models import AuditEvent, SignOff
from further_work import links, status
from further_work import selectors as orders
from further_work import services as work
from histology.microtomy import Cut, cut_slides
from histology.tests.test_staining_services import done, reject
from jobs.models import Notice
from reports import amendments, calls, content, selectors, services
from reports.models import (
    PRINTED_CALL_LOG,
    AmendmentRevision,
    ReportDestination,
    ReportFile,
    ReportVersion,
)
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import request_of, sign
from reports.tests.further_addenda import RESULTS, issue, request_for, review, step
from reports.tests.test_amendment_release import opening
from reports.tests.test_call_history import recipient as recipient
from reports.tests.test_call_history import recording
from reports.tests.test_copy_notices import reader
from reports.tests.test_delivery import add
from reports.tests.test_delivery import link as link
from reports.tests.test_report_call_log import AFTER, opened
from reports.tests.test_report_call_log import place as place
from reports.tests.test_review_round1_storage import archive
from signout import marker_selectors, markers
from signout.models import MarkerResultRevision

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

VALUES = {
    "narrative": "Synthetic wording alpha.",
    "intensity": "+0.00",
    "intensity_unit": "example units",
    "proportion": "-0012.340000",
    "proportion_unit": "other units",
}
REVISED = "Synthetic wording beta."
REASON = "Correct the synthetic entry."
STEP = timedelta(microseconds=1)


@pytest.fixture
def stain(supervisor):
    return setup.create_stain(
        actor=supervisor,
        code="EX01",
        name="Example marker",
        kind="ihc",
        clone="Internal example clone",
        supplier="Internal example supplier",
        protocol_note="Internal example note",
    )


@pytest.fixture
def choice(supervisor):
    entry = setup.create_marker_choice(actor=supervisor, code="CHOICE1", name="Example one")
    return catalog.current_marker_choice(entry)


def ordinary(bench, case, source_slide, stain):
    """An additional checked slide on the fixture's block."""
    first = source_slide.block.slides.count() + 1
    (slide,) = cut_slides(
        actor=bench,
        case_id=case.pk,
        cuts=[Cut(source_slide.block_id, first, 1)],
        kind="initial",
        stain=stain.pk,
    )
    done(bench, case, slide)
    return slide


def completed(actor, bench, case, target, stain):
    """Use one order and the ordinary signed-case completion services."""
    order = work.place(
        **(
            request_for(actor, case, target)
            | {
                "kind": stain.kind,
                "revision_id": catalog.current_revision(stain).pk,
            }
        )
    )
    work.produce(**step(bench, order, "produce"))
    work.start(**step(bench, order, "start"), stainer="Example")
    output = orders.detail(bench, case.pk, order.pk).output
    work.scan(**step(bench, order, "scan"), identifier=output)
    work.end(**step(bench, order, "end"))
    event = work.check(**step(bench, order, "check"))
    return links.for_addendum(actor, case.pk, event.pk)


def edit(actor, case, *, slide_id=None, completion_id=None):
    selected = {"slide_id": slide_id, "completion_id": completion_id}
    with one_reading():
        user = reading_account(request_of(actor))
        page = marker_selectors.editor(user, case.pk, **selected)
    assert page is not None
    return {"actor": actor, "case_id": case.pk, "token": page.token, **selected}


def record(actor, case, *, slide_id=None, completion_id=None, **values):
    return markers.save_result(
        **edit(actor, case, slide_id=slide_id, completion_id=completion_id), **values
    )


@pytest.fixture
def ready(slide_case, stain, histotechnologist):
    case, source = slide_case
    return case, ordinary(histotechnologist, case, source, stain)


@pytest.fixture
def followup(slide_case, stain, histotechnologist, signer):
    case, _ = slide_case
    target = sign(signer, case)
    return case, target, completed(signer, histotechnologist, case, target, stain)


def test_review_and_issue_freeze_only_checked_values_with_their_exact_recorders(
    signer,
    viewer_signer,
    supervisor,
    histotechnologist,
    stain,
    choice,
    ready,
    slide_case,
    identified,
    accessioner,
    link,
    clinic,
    other_clinic,
):
    case, first = ready
    second = ordinary(histotechnologist, case, slide_case[1], stain)
    excluded = ordinary(histotechnologist, case, slide_case[1], stain)
    recipient = add(accessioner, case, link)
    portal = reader(clinic, "example-reader")
    copy = reader(other_clinic, "example-copy")
    record(signer, case, slide_id=excluded.pk, narrative="Excluded example.")
    last = record(signer, case, slide_id=second.pk, narrative="Second example.")
    item = record(signer, case, slide_id=first.pk, choice_revision_id=choice.pk, **VALUES)
    reject(histotechnologist, case, excluded, to_cut_again=False, reason="Synthetic exclusion.")
    shown = selectors.preview_content(signer, case.pk)
    assert shown.content["patient"]["family_name"] is None
    assert not shown.blockers
    first_row, second_row = shown.content["markers"]
    assert first_row == {
        "part": "A",
        "output": item.output,
        "kind": "ihc",
        "code": stain.code,
        "name": stain.name,
        "revision": 1,
        "choice": {"code": choice.code, "name": choice.name, "revision": 1},
        **VALUES,
        "recorder": signoffs.name_of(signer),
        "recorded_at": content.iso_instant(item.recorded_at),
    }
    assert second_row["output"] == last.output and second_row["choice"] is None
    assert second_row["narrative"] == "Second example."
    for private in (identified.family_name, VALUES["narrative"], item.output, "+0.00"):
        assert private not in shown.seen
    with pytest.raises(PermissionDenied):
        selectors.preview_content(histotechnologist, case.pk)
    setup.update_stain(
        actor=supervisor,
        stain_id=stain.pk,
        expected_revision=stain.revision,
        reason=REASON,
        name="Another example name",
    )
    setup.update_marker_choice(
        actor=supervisor,
        choice_id=choice.choice_id,
        expected_revision=1,
        reason=REASON,
        is_active=False,
    )
    first_issue = sign(signer, case, seen=shown.seen)
    body = selectors.version_content(viewer_signer, first_issue.number)
    assert body["markers"] == shown.content["markers"]
    for internal in (stain.clone, stain.supplier, stain.protocol_note, "Excluded example."):
        assert internal not in json.dumps(body)
    assert ReportDestination.objects.get(version_id=first_issue.pk).recipient == recipient
    pdf = selectors.version_pdf(viewer_signer, first_issue.number)[1]
    for client in (portal, copy):
        assert selectors.portal_pdf(client, first_issue.number) == (first_issue.pk, pdf)
    with pytest.raises(PermissionDenied):
        selectors.version_content(signer, first_issue.number)
    audit = AuditEvent.objects.get(action=services.AUDIT_ACTION)
    notices = list(Notice.objects.filter(object_id=first_issue.pk).values())
    assert notices
    for value in (VALUES["narrative"], item.output, choice.name, "+0.00"):
        assert value not in str((audit.after, audit.before, notices))
    assert signoffs.intact(SignOff.objects.get(record_id=first_issue.pk))


@pytest.mark.parametrize("mode", ["original", "addition"])
def test_a_withdrawal_keeps_the_original_shape_but_invalidates_even_an_empty_review(
    mode, signer, viewer_signer, ready, stain, histotechnologist, monkeypatch
):
    case, slide = ready
    if mode == "original":
        selected = {"slide_id": slide.pk}

        def preview():
            return selectors.preview_content(signer, case.pk)

        def release(seen):
            return sign(signer, case, seen=seen)
    else:
        target = sign(signer, case)
        completion = completed(signer, histotechnologist, case, target, stain)
        selected = {"completion_id": completion.pk}

        def preview():
            return review(signer, case, target, completion.pk)

        def release(seen):
            return issue(signer, case, target, completion.pk, seen=seen)

    empty = preview()
    record(signer, case, **selected, **VALUES)
    active = preview()
    withdrawn = markers.withdraw_result(**edit(signer, case, **selected), reason=REASON)
    current = preview()
    assert len({empty.seen, active.seen, current.seen}) == 3
    if mode == "original":
        assert empty.content == current.content and "markers" not in current.content
    else:
        assert empty.markers == current.markers == [] and active.markers
    for stale in (empty, active):
        with pytest.raises(ValidationError) as refused:
            release(stale.seen)
        assert refused.value.code == "changed"
    with monkeypatch.context() as patch:
        patch.setattr(services, "_database_clock", lambda: withdrawn.recorded_at - STEP)
        with pytest.raises(ValidationError) as early:
            release(current.seen)
        assert early.value.code == "clock"
    made = release(current.seen)
    document = selectors.version_content(viewer_signer, made.number)
    assert "markers" not in document and "markers" not in document.get("addition", {})


def test_each_addition_uses_its_own_completion_and_requires_an_explicit_review(
    followup, signer, viewer_signer, histotechnologist, pathologist, stain, monkeypatch
):
    case, target, first = followup
    second = completed(signer, histotechnologist, case, target, stain)
    record(signer, case, completion_id=first.pk, **VALUES)
    shown = review(viewer_signer, case, target, first.pk)
    assert [row["output"] for row in shown.markers] == [first.output]
    assert shown.results == first.prefix + RESULTS
    with pytest.raises(ValidationError):
        review(signer, case, target, first.pk, results="")
    with pytest.raises(PermissionDenied):
        review(pathologist, case, target, first.pk)
    record(signer, case, completion_id=second.pk, narrative="Other output.")
    assert review(viewer_signer, case, target, first.pk).seen == shown.seen
    assert review(signer, case, target, None).markers == []
    before = archive(ReportVersion, ReportFile, SignOff, AuditEvent, MarkerResultRevision)

    def refuse(version_id):
        assert ReportVersion.objects.filter(pk=version_id, further_completion_id=first.pk).exists()
        raise RuntimeError("Synthetic notice failure.")

    with monkeypatch.context() as patch:
        patch.setattr(services.report_notices, "record_notices", refuse)
        with pytest.raises(RuntimeError, match="Synthetic notice failure"):
            issue(viewer_signer, case, target, first.pk, seen=shown.seen)
    assert archive(*before) == before
    assert status.awaiting().count() == 2
    one = issue(viewer_signer, case, target, first.pk, seen=shown.seen)
    two = issue(signer, case, target, second.pk)
    plain = addendum(signer, case, one)
    a = selectors.version_content(viewer_signer, one.number)
    b = selectors.version_content(viewer_signer, two.number)
    assert "markers" not in a and a["addition"]["markers"] == shown.markers
    assert a["addition"]["changes"] == ["Addendum text", "Further-work results", "Marker results"]
    assert a["addition"]["markers"][0]["recorder"] == signoffs.name_of(signer)
    assert a["signature"]["signer"]["name"] == signoffs.name_of(viewer_signer)
    assert [row["output"] for row in b["addition"]["markers"]] == [second.output]
    assert "markers" not in selectors.version_content(viewer_signer, plain.number)["addition"]
    assert not status.awaiting().exists()


def test_amendments_follow_the_shared_source_and_only_the_selected_addition_chain(
    ready, signer, viewer_signer, stain, histotechnologist
):
    case, slide = ready
    shared = record(signer, case, slide_id=slide.pk, **VALUES)
    first = sign(signer, case)
    completion = completed(signer, histotechnologist, case, first, stain)
    record(signer, case, completion_id=completion.pk, narrative="First additional example.")
    second = issue(signer, case, first, completion.pk)
    before = archive(ReportVersion, ReportFile)
    earlier = selectors.version_content(viewer_signer, second.number)
    shared_key = f"marker:{shared.output}:intensity"
    extra_key = f"marker:{completion.output}:narrative"
    values = [(extra_key, REVISED), (shared_key, "-0.000")]
    head = saved(viewer_signer, case, second, values=values)
    assert head.changes == [
        f"Marker intensity ({shared.output})",
        f"Marker text ({completion.output})",
    ]
    proposal = amendments.preview_amendment(
        viewer_signer, case.pk, second.pk, expected_revision=head.revision
    )
    assert proposal.values == dict(values) and proposal.changes == tuple(head.changes)
    revised = amendment(viewer_signer, case, second, seen=proposal.seen)
    current = selectors.version_content(viewer_signer, revised.number)
    attribution = {
        "corrected_in": revised.number,
        "recorder": signoffs.name_of(viewer_signer),
        "recorded_at": content.iso_instant(revised.signed_at),
    }
    assert current["markers"] == [earlier["markers"][0] | {"intensity": "-0.000"} | attribution]
    extra = current["amendment"]
    assert extra["preserved"] == {
        "version": earlier["version"],
        "signature": earlier["signature"],
        **{key: earlier["addition"][key] for key in ("target", "text", "results", "markers")},
    }
    assert extra["markers"] == [
        earlier["addition"]["markers"][0] | {"narrative": REVISED} | attribution
    ]
    # A sibling issue inherits shared corrections only, even when targeting the correction.
    next_issue = addendum(signer, case, revised)
    sibling = selectors.version_content(viewer_signer, next_issue.number)
    assert sibling["markers"] == current["markers"]
    assert "markers" not in sibling["addition"] and "amendment" not in sibling
    with pytest.raises(ValidationError):
        saved(signer, case, next_issue, values=[(extra_key, "Foreign output")])
    other = amendment(signer, case, first, values=[("site:A", "Second example site")])
    unrelated = selectors.version_content(viewer_signer, other.number)
    assert "markers" not in unrelated["amendment"] and unrelated["amendment"]["preserved"] is None
    again = amendment(signer, case, revised, values=[("comment:A", "Third example")])
    latest = selectors.version_content(viewer_signer, again.number)
    assert latest["parts"] == unrelated["parts"]
    assert latest["amendment"]["preserved"] == extra["preserved"]
    assert latest["amendment"]["markers"] == extra["markers"]
    assert latest["markers"] == current["markers"]
    final = amendment(signer, case, again, values=[(extra_key, "Final example.")])
    updated = selectors.version_content(viewer_signer, final.number)
    assert updated["amendment"]["preserved"] == extra["preserved"]
    assert updated["amendment"]["markers"][0] == extra["markers"][0] | {
        "corrected_in": final.number,
        "narrative": "Final example.",
        "recorder": signoffs.name_of(signer),
        "recorded_at": content.iso_instant(final.signed_at),
    }
    for model, rows in before.items():
        assert list(model.objects.order_by("pk").values()[: len(rows)]) == rows
    for event in AuditEvent.objects.filter(object_type="reports.reportversion"):
        assert REVISED not in str(event.after) and completion.output not in str(event.after)


def test_marker_choice_and_mixed_corrections_retain_catalog_and_communication_history(
    ready, signer, viewer_signer, choice, supervisor, accessioner, recipient, place
):
    case, slide = ready
    item = record(signer, case, slide_id=slide.pk, **VALUES)
    first = sign(signer, case)
    place(AFTER)
    calls.record_call(**recording(accessioner, case, recipient))
    changes = opened(signer, case, first)
    field = f"marker:{item.output}:choice"
    edit = amendments.amendment_editor(signer, case.pk, first.pk)
    choice_field = next(f for f in edit.fields if f.key == field)
    assert choice_field.marker_attribute == "choice" and choice_field.required is False
    assert choice.name in dict(choice_field.choices)[str(choice.pk)]
    assert VALUES["narrative"] not in repr(edit.fields)
    assert not edit.has_identity and edit.values == {}
    changes["values"] = [
        (field, str(choice.pk)),
        (f"marker:{item.output}:narrative", ""),
        ("site:A", "Revised example site"),
    ]
    head = amendments.save_amendment(**changes)
    assert head.changes == [
        "Site (A)",
        f"Marker result ({item.output})",
        f"Marker text ({item.output})",
        PRINTED_CALL_LOG,
    ]
    preview = amendments.preview_amendment(
        signer, case.pk, first.pk, expected_revision=head.revision
    )
    setup.update_marker_choice(
        actor=supervisor,
        choice_id=choice.choice_id,
        expected_revision=1,
        reason=REASON,
        is_active=False,
    )
    assert not catalog.offered_marker_choices().exists()
    edit = amendments.amendment_editor(signer, case.pk, first.pk)
    assert (
        choice.name in dict(next(f for f in edit.fields if f.key == field).choices)[str(choice.pk)]
    )
    issued = amendment(signer, case, first, seen=preview.seen)
    frozen = selectors.version_content(viewer_signer, issued.number)
    assert frozen["markers"][0]["choice"] == {
        "name": choice.name,
        "code": choice.code,
        "revision": choice.sequence,
    }
    assert frozen["markers"][0]["narrative"] == "" and frozen["call_log"]["entries"]
    assert frozen["amendment"]["changes"] == head.changes


def test_only_an_existing_output_can_be_changed_and_must_still_have_a_result(
    ready, signer, choice, supervisor, viewer_signer, pathologist
):
    case, slide = ready
    row = record(signer, case, slide_id=slide.pk, **VALUES)
    target = sign(signer, case)
    options = opening(signer, case, target)
    amendments.open_amendment(**options)
    key = f"marker:{row.output}:"
    setup.update_marker_choice(
        actor=supervisor,
        choice_id=choice.choice_id,
        expected_revision=1,
        reason=REASON,
        name="New example choice",
    )
    for invalid in (
        [("marker:0:narrative", REVISED)],
        [(key + "recorder", "Other")],
        [(key + "narrative", "")],
        [(key + "narrative", VALUES["narrative"])],
        [(key + "intensity", "")],
        [(key + "intensity", 1.5)],
        [(key + "proportion", "0.1234567")],
        [(key + "proportion_unit", "Multi\nline")],
        [(key + "choice", str(choice.pk))],
        [(key + "choice", "1e3")],
        [(key + "choice", str(2**63))],
        [(key + "intensity", "0"), (key + "intensity", "1")],
    ):
        with pytest.raises(ValidationError) as invalid_change:
            saved(signer, case, target, values=invalid)
        assert VALUES["narrative"] not in str(invalid_change.value)
    assert AmendmentRevision.objects.count() == 1
    for denied in (viewer_signer, pathologist):
        with pytest.raises(PermissionDenied):
            amendments.amendment_editor(denied, case.pk, target.pk)
    head = saved(
        signer, case, target, values=[(key + "intensity", ""), (key + "intensity_unit", "")]
    )
    preview = amendments.preview_amendment(
        signer, case.pk, target.pk, expected_revision=head.revision
    )
    signer.user_permissions.clear()
    with pytest.raises(PermissionDenied):
        amendment(signer, case, target, seen=preview.seen)
    assert ReportVersion.objects.count() == 1
