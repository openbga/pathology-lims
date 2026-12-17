"""Cytology forms and reads through the staff session, with synthetic case records."""

from decimal import Decimal

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.timezone import localtime

from cases.tests import issued
from catalog.models import CaseType
from catalog.selectors import current_revision
from catalog.services import update_stain
from core.models import AccessCapacity, AccessKind, AccessRecord
from cytology import views
from cytology.models import PartRecord, Screening, Workflow
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.models import Block, Slide
from histology.services import withdraw_block
from histology.tests.conftest import he as he
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import cut, done, reject
from referrals import dispatch, returns
from referrals.tests.test_dispatch import inside as inside
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_dispatch import scanning, sending
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

from .screen_helpers import block, direct, screen
from .screen_helpers import checked_direct as checked_direct

pytestmark = pytest.mark.django_db


def url(name, subject, *args):
    return reverse(f"cytology:{name}", args=(subject.pk, *args))


def action_url(case, item, action="screen", kind="slide"):
    return url("screening-action", case, kind, item.pk, action)


def token(client, path):
    page = client.get(path)
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    return page.context["form"]["evidence"].value()


def case_access(case, account):
    return AccessRecord.objects.filter(
        account=account,
        capacity=AccessCapacity.LABORATORY,
        kind=AccessKind.RECORD,
        object_type="cases.case",
        object_id=str(case.pk),
    )


def test_case_link_uses_immutable_route_and_staff_role(
    client, screener, pathologist, billing, accessioner, accession_args, patient, clinic, make_user
):
    case_type = CaseType.objects.create(
        code="LOCAL", name="Local cytology", kind="nongyn_cytology", prefix="X"
    )
    case = accession_case(actor=accessioner, **accession_args(case_type=case_type))
    regular = accession_case(actor=accessioner, **accession_args())
    link = url("case", case)
    assert link == f"/cytology/cases/{case.pk}/"
    for reader in (screener, pathologist):
        client.force_login(reader)
        assert link.encode() in client.get(reverse("cases:detail", args=[case.pk])).content
        page = client.get(link)
        assert page.status_code == 200 and "no-store" in page["Cache-Control"]
        assert b"No preparations recorded" in page.content
        assert patient.given_names.encode() not in page.content
        assert patient.number.encode() not in page.content
        assert case_access(case, reader).count() == 2
        assert case_access(case, reader).latest("pk").patient_at_read_id == patient.pk
        assert client.head(link).status_code == 200
        assert case_access(case, reader).count() == 2
        assert client.get(url("case", regular)).status_code == 404
        assert not case_access(regular, reader).exists()
    client.force_login(billing)
    assert link.encode() not in client.get(reverse("cases:detail", args=[case.pk])).content
    before = case_access(case, billing).count()
    assert client.get(link).status_code == 403
    assert case_access(case, billing).count() == before
    portal = make_user("cytology-portal-test", client=clinic)
    client.force_login(portal)
    assert client.get(link).status_code == 403
    assert not case_access(case, portal).exists()


def test_older_cytology_case_keeps_grossing_and_has_no_cytology_action(
    client, screener, accessioner, accession_args, nongyn
):
    # An accession predating the marker has the same case type but no workflow row.
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE cases_case DISABLE TRIGGER cytology_workflow_accession")
    case = accession_case(actor=accessioner, **accession_args(case_type=nongyn))
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("ALTER TABLE cases_case ENABLE TRIGGER cytology_workflow_accession")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")
    assert not Workflow.objects.filter(pk=case.pk).exists()
    client.force_login(screener)
    page = client.get(reverse("cases:detail", args=[case.pk]))
    assert b"original Grossing and Slides workflow" in page.content
    assert reverse("histology:case", args=[case.pk]).encode() in page.content
    assert url("case", case).encode() not in page.content
    assert client.get(url("case", case)).status_code == 404


def test_part_details_keep_exact_volume_and_allow_reasoned_correction(
    client, screener, cyto_case, cyto_parts
):
    case, part = cyto_case, cyto_parts[0]
    client.force_login(screener)
    path = url("part-record", case, part.pk)
    data = {"evidence": token(client, path), "volume": "000.0900", "adequacy": "Local wording."}
    invalid = client.post(path, data | {"volume": "m12"})
    assert invalid.status_code == 200 and invalid.context["form"].has_error("volume")
    assert invalid.context["form"]["adequacy"].value() == data["adequacy"]
    assert case_access(case, screener).count() == 2
    assert client.post(path, data).status_code == 302
    entry = PartRecord.objects.get()
    assert entry.volume == "000.0900" and entry.volume_value == Decimal("0.09")
    assert entry.adequacy == data["adequacy"]
    retry = client.post(path, data)
    assert retry.status_code == 409 and b"Local wording" not in retry.content
    form = client.get(path).context["form"]
    assert form["volume"].value() == entry.volume
    data = data | {"evidence": form["evidence"].value(), "volume": ""}
    assert client.post(path, data).context["form"].has_error("reason")
    assert client.post(path, data | {"reason": "Corrected the entry."}).status_code == 302
    history = client.get(url("part", case, part.pk))
    assert b"000.0900" in history.content and b"Corrected the entry." in history.content
    assert PartRecord.objects.latest("number").previous_id == entry.pk


def test_direct_and_cell_block_post_only_the_reviewed_choices(
    client, screener, cyto_case, cyto_parts, he, monkeypatch
):
    case, part = cyto_case, cyto_parts[0]
    client.force_login(screener)
    direct_path = url("direct", case, part.pk)
    block_path = url("cell-block", case, part.pk)
    form = client.get(direct_path).context["form"]
    assert form["kind"].value() is None and form["stain_revision_id"].value() is None
    data = {
        "evidence": form["evidence"].value(),
        "kind": "cytospin",
        "stain_revision_id": current_revision(he).pk,
    }
    assert client.post(direct_path, data | {"kind": ""}).context["form"].has_error("kind")
    assert (
        client.post(direct_path, data | {"stain_revision_id": 0})
        .context["form"]
        .has_error("stain_revision_id")
    )
    mixed = client.post(direct_path, data | {"block_id": 1})
    assert mixed.status_code == 409 and not Slide.objects.exists()
    duplicate = client.post(direct_path, data | {"kind": ["smear", "cytospin"]})
    assert duplicate.status_code == 409 and not Slide.objects.exists()

    original = views.record_direct

    def shared_error(**kwargs):
        raise ValidationError({"stain": "Synthetic shared validation."})

    with monkeypatch.context() as patch:
        patch.setattr(views, "record_direct", shared_error)
        form = client.post(direct_path, data).context["form"]
        assert "Synthetic shared validation." in form.non_field_errors()
    assert views.record_direct is original

    old_block = token(client, block_path)
    assert client.post(direct_path, data).status_code == 302
    assert Slide.objects.get().number == 1 and Slide.objects.get().block_id is None
    old = client.post(block_path, {"evidence": old_block, "content_note": "Discarded note."})
    assert old.status_code == 409 and b"Discarded note." not in old.content
    data = {"evidence": token(client, block_path)}
    assert client.post(block_path, data).context["form"].has_error("content_note")
    assert (
        client.post(block_path, data | {"content_note": "Synthetic material."}).status_code == 302
    )
    assert Block.objects.get().number == 1
    response = client.get(url("case", case))
    assert b">A-1</a>" in response.content and b">A1</a>" in response.content
    assert b"Slide checks are still outstanding." in response.content
    assert b"Record the part&#x27;s adequacy first." in response.content


def test_screening_must_name_exact_roster_and_its_author_owns_changes(
    client, screener, checked_direct, cyto_case, make_user, pathologist
):
    case, item = cyto_case, checked_direct
    path = action_url(case, item)
    client.force_login(screener)
    page = client.get(path)
    assert b"Checked slides for this screening" in page.content and b"A-1" in page.content
    assert b"data-vr-keep" not in page.content
    data = {"evidence": page.context["form"]["evidence"].value(), "notes": "Original wording."}
    for missing in ({}, {"reviewed": "false"}, {"reviewed": "arbitrary"}):
        form = client.post(path, data | missing).context["form"]
        assert form.has_error("reviewed") and form["notes"].value() == data["notes"]
        assert not Screening.objects.exists()
    assert client.post(path, data | {"reviewed": "on"}).status_code == 302
    first = Screening.objects.get()
    assert first.recorded_by_id == screener.pk
    assert list(first.slides.values_list("slide_id", "revision")) == [(item.pk, item.revision)]
    replay = client.post(path, data | {"reviewed": "on", "notes": "Discarded replay."})
    assert replay.status_code == 409 and b"Discarded replay." not in replay.content

    correction = action_url(case, item, "correct")
    form = client.get(correction).context["form"]
    assert form["notes"].value() == data["notes"]
    update = {"evidence": form["evidence"].value(), "reviewed": "on", "notes": "Fixed wording."}
    assert client.post(correction, update).context["form"].has_error("reason")
    assert client.post(correction, update | {"reason": "Corrected."}).status_code == 302
    second = Screening.objects.get(number=2)
    assert second.action == "correct" and second.previous_id == first.pk

    another = make_user("another-page-screener", "cytotechnologist")
    client.force_login(another)
    assert client.get(correction).context["form"] is None
    assert client.get(action_url(case, item, "void")).context["form"] is None
    form = client.get(path).context["form"]
    assert form["notes"].value() is None
    data = {"evidence": form["evidence"].value(), "reviewed": "on", "reason": "New review."}
    assert client.post(path, data).status_code == 302
    third = Screening.objects.get(number=3)
    assert third.notes == "" and third.recorded_by_id == another.pk

    void = action_url(case, item, "void")
    data = {"evidence": token(client, void), "reason": "Mistaken entry."}
    assert client.post(void, data | {"notes": "Mixed action."}).status_code == 409
    assert client.post(void, data).status_code == 302
    client.force_login(pathologist)
    history = client.get(url("preparation", case, "slide", item.pk))
    assert b"Screening voided" in history.content and b"Original wording." in history.content
    assert b"Fixed wording." in history.content and b"Historical" in history.content
    assert client.get(path).status_code == 403


def test_move_and_role_loss_get_fresh_scope_before_redisplaying_failed_input(
    client, screener, cyto_case, cyto_parts, supervisor, other_patient, monkeypatch
):
    case, part = cyto_case, cyto_parts[0]
    client.force_login(screener)
    path = url("part-record", case, part.pk)
    data = {"evidence": token(client, path), "adequacy": "Discard typed content."}
    move(supervisor, case.pk, other_patient)
    failed = client.post(path, data, headers={"X-VR-Form": "1"})
    assert failed.status_code == 409 and b"Discard typed content." not in failed.content
    assert b"data-vr-form-page" in failed.content
    assert case_access(case, screener).latest("pk").patient_at_read_id == other_patient.pk

    # The error comes back after a grant changed between the first reading and redisplay.
    reviewer = Group.objects.get_or_create(name="supervisor")[0]
    screen_role = screener.groups.get(name="cytotechnologist")

    def lose_role(**kwargs):
        screener.groups.add(reviewer)
        screener.groups.remove(screen_role)
        raise ValidationError({"adequacy": "Synthetic refusal."})

    data["evidence"] = token(client, path)
    before = case_access(case, screener).count()
    monkeypatch.setattr(views, "record_part", lose_role)
    response = client.post(path, data, headers={"X-VR-Form": "1"})
    assert response.status_code == 403 and b"Discard typed content." not in response.content
    assert response["HX-Redirect"] == path
    assert not PartRecord.objects.exists() and case_access(case, screener).count() == before
    assert client.get(url("part", case, part.pk)).status_code == 200


def test_hold_rejection_withdrawal_and_cancellation_leave_history(
    client, screener, cyto_case, cyto_parts, accessioner, supervisor, reason, checked_direct
):
    case, part = cyto_case, cyto_parts[0]
    cell_block = block(screener, part)
    client.force_login(screener)
    held = raised(accessioner, case, reason, part)
    page = client.get(url("part", case, part.pk))
    assert b"On requisition hold" in page.content and page.context["block_block"]
    assert not page.context["direct_block"]
    screen(screener, case, notes="Historical screening wording.")
    decided(accessioner, held)
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=cell_block.pk,
        expected_revision=cell_block.revision,
        reason="Duplicate block.",
    )
    preparation = client.get(url("preparation", case, "block", cell_block.pk))
    assert b"Block withdrawn" in preparation.content and b"Synthetic block." in preparation.content
    held = raised(accessioner, case, reason, part)
    decided(accessioner, held, outcome="reject", reviewed_material=True)
    response = client.get(url("part", case, part.pk))
    assert b"Part rejected" in response.content
    assert response.context["direct_block"] and response.context["entry_block"]
    assert (
        b"Historical screening wording."
        in client.get(url("preparation", case, "slide", checked_direct.pk)).content
    )
    issued.cancel_case(actor=accessioner, case_id=case.pk, reason="Closed example.")
    record = client.get(reverse("cases:detail", args=[case.pk]))
    assert b"Cytology history" in record.content
    response = client.get(url("case", case))
    assert b"read-only" in response.content
    assert client.get(url("part-record", case, cyto_parts[1].pk)).context["form"] is None


def test_cytology_summary_paginates_with_constant_queries(
    client, screener, cyto_case, cyto_parts, he
):
    client.force_login(screener)
    path = url("case", cyto_case)
    direct(screener, cyto_parts[0], he)
    assert client.get(path).status_code == 200  # Warm the signed-in shell before measuring.
    with CaptureQueriesContext(connection) as first:
        initial = client.get(path)
    assert initial.status_code == 200 and len(initial.context["material"]) == 1

    for _ in range(12):
        direct(screener, cyto_parts[0], he)
    with CaptureQueriesContext(connection) as later:
        expanded = client.get(path)
    assert expanded.status_code == 200 and len(expanded.context["material"]) == 12
    with CaptureQueriesContext(connection) as second_page:
        page = client.get(path, {"preparations": 2, "notes": "Unsupported query value"})
    assert len(first) == len(later) == len(second_page)
    assert page.status_code == 200
    assert b"Unsupported+query+value" not in page.content
    assert page.context["material"].paginator.count == 13
    assert tuple(row.code for row, _ in page.context["material"]) == ("A-13",)


def test_a_changed_catalog_does_not_accept_earlier_or_substituted_revision(
    client, screener, supervisor, cyto_case, cyto_parts, he
):
    path = url("direct", cyto_case, cyto_parts[0].pk)
    client.force_login(screener)
    old = current_revision(he).pk
    data = {"evidence": token(client, path), "kind": "cytospin", "stain_revision_id": old}
    edited = update_stain(
        actor=supervisor,
        stain_id=he.pk,
        expected_revision=he.revision,
        reason="Corrected synthetic catalog wording.",
        name="Example renamed stain",
    )
    new = current_revision(edited).pk
    assert new != old
    assert client.post(path, data).status_code == 409
    assert client.post(path, data | {"stain_revision_id": new}).status_code == 409
    assert not Slide.objects.exists()
    data |= {"evidence": token(client, path), "stain_revision_id": new}
    assert client.post(path, data).status_code == 302
    assert Slide.objects.get().stain_revision_id == new


def test_block_roster_excludes_other_slides_and_outstanding_send_out_needs_return(
    client,
    screener,
    cyto_case,
    cyto_parts,
    supervisor,
    histotechnologist,
    checked_direct,
    outside,
    inside,
):
    case, part, bench = cyto_case, cyto_parts[0], histotechnologist
    cell = block(screener, part)
    checked, rejected = cut(bench, case, cell, count=2)
    cut(bench, case, cell, kind="unstained")
    done(bench, case, checked, rejected)
    reject(bench, case, rejected, to_cut_again=False)
    client.force_login(screener)
    detail_path = url("preparation", case, "block", cell.pk)
    detail = client.get(detail_path)
    assert list(slide.code for slide in detail.context["preparation"].slides) == ["A1-1"]
    assert [slide.code for slide in detail.context["excluded"]] == ["A1-2", "A1-3"]
    assert (
        b"Rejected, not cut again" in detail.content
        and b"Unstained, kept in histology" in detail.content
    )
    path = action_url(case, cell, kind="block")
    old = token(client, path)
    sent = dispatch.send(**sending(supervisor, case, outside, checked))
    response = client.get(path)
    assert response.context["form"] is None and b"out on a send-out" in response.content
    returns.scan(**scanning(supervisor, sent, inside))
    data = {"evidence": old, "reviewed": "on", "notes": "Discard old roster acknowledgement."}
    refused = client.post(path, data)
    assert refused.status_code == 409 and b"Discard old roster" not in refused.content
    assert client.post(path, data | {"evidence": token(client, path)}).status_code == 302
    screening = Screening.objects.get()
    assert screening.block_id == cell.pk and screening.slide_id is None
    assert list(screening.slides.values_list("slide_id", flat=True)) == [checked.pk]
    assert checked_direct.pk != checked.pk


def test_void_from_an_older_tab_identifies_the_latest_screening(
    client, screener, cyto_case, checked_direct, make_user, pathologist
):
    case = cyto_case
    screen(screener, case, notes="Earlier wording.")
    client.force_login(screener)
    void = action_url(case, checked_direct, "void")
    older = client.get(url("preparation", case, "slide", checked_direct.pk))
    assert void.encode() in older.content and b"Earlier wording." in older.content
    old_token = token(client, void)

    # Another tab corrects the notes before the old preparation's link opens.
    corrected = screen(
        screener, case, action="correct", notes="Revised\n  wording.", reason="Fixed wording."
    )
    before = case_access(case, screener).count()
    stale = client.post(void, {"evidence": old_token, "reason": "Discard this reason."})
    assert stale.status_code == 409 and stale.context["form"] is None
    assert b"Discard this reason." not in stale.content and b"Revised" not in stale.content
    assert case_access(case, screener).count() == before + 1
    assert Screening.objects.count() == 2

    screener.first_name = "Updated"
    screener.save(update_fields=["first_name"])
    page = client.get(void, headers={"X-VR-Form": "1"})
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    assert case_access(case, screener).count() == before + 2
    assert case_access(case, screener).latest("pk").patient_at_read_id == case.patient_id
    assert b"Screening to void" in page.content and "2 · Notes corrected".encode() in page.content
    assert f"<dt>Recorded by</dt><dd>{corrected.recorder}</dd>".encode() in page.content
    assert localtime(corrected.recorded_at).isoformat().encode() in page.content
    assert b"The void will be recorded as Updated." in page.content
    assert b"Checked slides at entry" in page.content and b">A-1</span>" in page.content
    assert b'<dd class="vr-verbatim">Revised\n  wording.</dd>' in page.content
    assert b"Earlier wording." not in page.content and b"data-vr-keep" not in page.content
    assert page.context["form"]["evidence"].value() != old_token

    other = make_user("other-screener", "cytotechnologist")
    client.force_login(other)
    blocked = client.get(void)
    assert blocked.context["form"] is None and b"Revised" not in blocked.content
    client.force_login(pathologist)
    assert client.get(void).status_code == 403
    assert not case_access(case, pathologist).exists()


def native_text(limit):
    # Keep a blank line, indentation and spacing inside the text.
    prefix = "Example  text\r\n\r\n  "
    return prefix + "x" * (limit - len(prefix.replace("\r\n", "\n")))


def test_native_part_and_block_text_counts_line_breaks_once(
    client, screener, cyto_case, cyto_parts
):
    client.force_login(screener)
    path = url("part-record", cyto_case, cyto_parts[0].pk)
    adequacy = native_text(2000)
    data = {"evidence": token(client, path), "adequacy": adequacy}
    invalid = client.post(path, data | {"adequacy": adequacy + "x"})
    assert invalid.context["form"].has_error("adequacy", "max_length")
    assert client.post(path, data).status_code == 302
    saved = PartRecord.objects.get()
    assert saved.adequacy == adequacy.replace("\r\n", "\n")

    reason = native_text(1000)
    data.update(evidence=token(client, path), reason=reason)
    unchanged = client.post(path, data)
    assert unchanged.context["form"].has_error("__all__", "unchanged")
    assert PartRecord.objects.count() == 1
    data["volume"] = "1"
    invalid = client.post(path, data | {"reason": reason + "x"})
    assert invalid.context["form"].has_error("reason", "max_length")
    assert client.post(path, data).status_code == 302
    assert PartRecord.objects.get(number=2).reason == reason.replace("\r\n", "\n")

    path = url("cell-block", cyto_case, cyto_parts[0].pk)
    note = native_text(200)
    data = {"evidence": token(client, path), "content_note": note}
    invalid = client.post(path, data | {"content_note": note + "x"})
    assert invalid.context["form"].has_error("content_note", "max_length")
    assert client.post(path, data).status_code == 302
    assert Block.objects.get().content_note == note.replace("\r\n", "\n")


def test_native_screening_notes_and_reason_count_line_breaks_once(
    client, screener, cyto_case, checked_direct
):
    client.force_login(screener)
    path = action_url(cyto_case, checked_direct)
    notes = native_text(4000)
    data = {"evidence": token(client, path), "notes": notes, "reviewed": "on"}
    invalid = client.post(path, data | {"notes": notes + "x"})
    assert invalid.context["form"].has_error("notes", "max_length")
    assert client.post(path, data).status_code == 302
    assert Screening.objects.get().notes == notes.replace("\r\n", "\n")

    path = action_url(cyto_case, checked_direct, "correct")
    reason = native_text(1000)
    data.update(evidence=token(client, path), reason=reason)
    unchanged = client.post(path, data)
    assert unchanged.context["form"].has_error("notes")
    assert b"Change the notes before saving a correction." in unchanged.content
    assert Screening.objects.count() == 1
    data["notes"] = ""
    invalid = client.post(path, data | {"reason": reason + "x"})
    assert invalid.context["form"].has_error("reason", "max_length")
    assert client.post(path, data).status_code == 302
    assert Screening.objects.get(number=2).reason == reason.replace("\r\n", "\n")
    void = client.get(action_url(cyto_case, checked_direct, "void"))
    assert b"No screening notes" in void.content and b"Example  text" not in void.content
