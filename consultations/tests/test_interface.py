"""Receipt review, protected source history and corrections through their staff pages."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cases.models import Case, CaseCorrection
from cases.tests.test_correction_pages import details, part_details
from cases.tests.test_correction_services import cancel
from cases.tests.test_pages import data as data
from catalog.services import create_stain, update_stain
from clients.models import ClientSite, Clinician, ClinicianAffiliation
from consultations.models import ReceiptLine, ReceiptRevision, SourceRevision
from core import reveal_confirmation
from core.models import AccessKind, AccessRecord, RevealConfirmationRule
from patients.services import add_identifier

from .arrivals import DIAGNOSIS, MARKING, REFERENCE
from .arrivals import consultation_args as consultation_args
from .test_corrections import outside as outside
from .test_intake import commit_checks

pytestmark = pytest.mark.django_db


@pytest.fixture
def posted(
    data,
    consultation_type,
    referring_lab,
    referring_site,
    referring_pathologist,
    receiving_location,
):
    url = f"{reverse('cases:new')}?client={referring_lab.pk}"
    case = {key: value for key, value in data.items() if not key.startswith("part-")}
    return url, {
        **case,
        "case_type": consultation_type.pk,
        "site": referring_site.pk,
        "ordering_clinician": referring_pathologist.pk,
        "submitter_reference": REFERENCE,
        "location_revision": receiving_location.revisions.get().pk,
        "diagnosis": DIAGNOSIS,
        "outside-group-TOTAL_FORMS": "2",
        "outside-group-INITIAL_FORMS": "0",
        "outside-group-1-site_text": "Example second group",
        "outside-item-TOTAL_FORMS": "4",
        "outside-item-INITIAL_FORMS": "0",
        "outside-item-0-part_sequence": "1",
        "outside-item-0-kind": "block",
        "outside-item-0-marking": MARKING,
        "outside-item-1-part_sequence": "1",
        "outside-item-1-kind": "slide",
        "outside-item-1-parent_key": "1",
        "outside-item-1-unmarked": "on",
        "outside-item-2-part_sequence": "2",
        "outside-item-2-kind": "tissue",
        "outside-item-2-marking": "  Outside 02 ",
        "outside-item-3-part_sequence": "2",
        "outside-item-3-kind": "slide",
        "outside-item-3-unmarked": "on",
    }


def confirmed(result, data):
    assert result.status_code == 200
    assert b"Reviewed outside receipt" in result.content, (
        result.context["form"].errors,
        result.context["formset"].errors,
        result.context["outside_items"].errors,
    )
    form = result.context["form"]
    return {
        **data,
        "party_shown": form["party_shown"].value(),
        "receipt_shown": form["receipt_shown"].value(),
        "confirm_receipt": "on",
    }


def test_review_preserves_order_relationships_and_exact_retry(client, accessioner, posted):
    client.force_login(accessioner)
    url, data = posted
    response = client.post(url, data)
    review = confirmed(response, data)
    assert not Case.objects.exists()
    for token in ("party_shown", "receipt_shown"):
        for value in (DIAGNOSIS, MARKING, REFERENCE):
            assert value not in review[token]
    unchecked = client.post(url, {**review, "confirm_receipt": ""})
    assert b"Confirm that you reviewed the outside receipt." in unchecked.content
    assert not Case.objects.exists()
    result = client.post(url, review)
    assert result.status_code == 302, result.context["form"].errors if result.context else ""
    commit_checks()
    case = Case.objects.get()
    original = SourceRevision.objects.get()
    rows = list(ReceiptLine.objects.order_by("sequence"))
    assert case.submitter_reference == original.reference == REFERENCE
    assert original.diagnosis == DIAGNOSIS and case.clinical_diagnosis == ""
    assert rows[1].slide.block_id == rows[0].block_id
    assert rows[3].slide.block_id is None
    assert rows[0].part.containers is None and rows[2].part.containers == 1
    assert rows[0].revisions.get().marking == MARKING
    for row in rows:
        assert row.placement.destination_id == data["location_revision"]
    again = client.post(url, review, follow=True)
    assert b"This form was already saved" in again.content
    assert Case.objects.count() == 1
    assert b"Received items in receipt order" in again.content
    assert MARKING.encode() not in again.content


def test_first_post_and_switch_require_only_explicit_discard(
    client, accessioner, data, consultation_type, referring_lab, surgical, clinic
):
    client.force_login(accessioner)
    url = f"{reverse('cases:new')}?client={referring_lab.pk}"
    fallback = client.get(reverse("cases:new"), {"referring": "1"})
    assert referring_lab.name.encode() in fallback.content
    assert clinic.name.encode() not in fallback.content
    data = {
        **data,
        "case_type": consultation_type.pk,
        "part-0-site_text": "",
        "part-0-procedure": "",
        "part-0-fixative": "",
        "part-MIN_NUM_FORMS": "1",
        "part-MAX_NUM_FORMS": "702",
    }
    first = client.post(url, data)
    assert b"Group A" in first.content and b"Received item 1" in first.content
    assert b"Discard material entries" not in first.content
    data["part-0-site_text"] = "Safe pending description"
    pending = client.post(url, data)
    assert b"Discard material entries" in pending.content
    assert b"Safe pending description" in pending.content
    assert b"Received item 1" not in pending.content
    swapped = client.post(url, {**data, "discard_case_type_fields": "1"})
    assert b"Received item 1" in swapped.content
    changed = client.post(
        url,
        {
            "case_type": surgical.pk,
            "outside-group-TOTAL_FORMS": "1",
            "outside-group-INITIAL_FORMS": "0",
            "outside-item-TOTAL_FORMS": "1",
            "outside-item-INITIAL_FORMS": "1",
            "outside-item-MIN_NUM_FORMS": "1",
            "outside-item-MAX_NUM_FORMS": "400",
            "outside-item-0-part_sequence": "1",
            "outside-item-0-marking": MARKING,
        },
    )
    assert b"Discard material entries" in changed.content
    assert MARKING.strip().encode() in changed.content
    assert not Case.objects.exists()


def test_stale_party_and_changed_review_are_refused(client, accessioner, posted, referring_site):
    client.force_login(accessioner)
    url, data = posted
    review = confirmed(client.post(url, data), data)
    modified = dict(review, **{"outside-item-1-parent_key": ""})
    newer = client.post(url, modified)
    assert b"Reviewed outside receipt" in newer.content and not Case.objects.exists()
    assert newer.context["form"]["receipt_shown"].value() != review["receipt_shown"]
    referring_site.name = "Updated synthetic office"
    referring_site.revision += 1
    referring_site.save()
    stale = client.post(url, review)
    assert "Review the current referring laboratory" in str(stale.context["form"].errors)
    assert not Case.objects.exists()


def test_blank_extra_needs_group_and_kind_or_explicit_removal(client, accessioner, posted):
    client.force_login(accessioner)
    url, data = posted
    data = {
        **data,
        "outside-item-TOTAL_FORMS": "5",
        "outside-item-4-part_sequence": "",
        "outside-item-4-kind": "",
    }

    result = client.post(url, data)

    assert result.status_code == 200
    items = result.context["outside_items"]
    assert set(items.forms[4].errors) == {"part_sequence", "kind"}
    assert items.forms[4].fields["part_sequence"].widget.attrs["autofocus"]
    assert items.forms[0]["marking"].value() == MARKING
    assert result.context["form"]["diagnosis"].value() == DIAGNOSIS
    assert not Case.objects.exists()

    data["outside-item-4-DELETE"] = "on"
    result = client.post(url, data)
    review = confirmed(result, data)
    assert not result.context["outside_items"].forms[4].errors
    assert client.post(url, review).status_code == 302
    assert ReceiptLine.objects.count() == 4


def test_removing_every_received_item_preserves_inputs_and_blocks_review(
    client, accessioner, posted
):
    client.force_login(accessioner)
    url, data = posted
    data = {
        **data,
        **{f"outside-item-{index}-DELETE": "on" for index in range(4)},
    }

    result = client.post(url, data)

    assert result.status_code == 200
    items = result.context["outside_items"]
    assert b"Keep at least one received item." in result.content
    assert items.forms[0]["marking"].value() == MARKING
    assert items.forms[0].fields["DELETE"].widget.attrs["autofocus"]
    assert b"Reviewed outside receipt" not in result.content
    assert not Case.objects.exists()


@pytest.mark.parametrize(
    ("redraw_action", "reselect"), [("add_outside_item", True), ("find_patient", False)]
)
def test_unavailable_stain_requires_a_new_choice_and_review(
    client, accessioner, make_user, posted, redraw_action, reselect
):
    keeper = make_user("example-catalog-admin", "admin")
    stain = create_stain(actor=keeper, code="EXSTAIN", name="Old example request", kind="special")
    previous = stain.revisions.get().pk
    client.force_login(accessioner)
    url, data = posted
    stain_field = "outside-item-1-stain_revision"
    data[stain_field] = previous
    review = confirmed(client.post(url, data), data)
    change = {"name": "Current example request"} if reselect else {"is_active": False}
    stain = update_stain(
        actor=keeper,
        stain_id=stain.pk,
        expected_revision=stain.revision,
        reason="Example catalog change.",
        **change,
    )

    redraw = client.post(url, {**review, redraw_action: "1"})
    form = redraw.context["form"]
    item = redraw.context["outside_items"].forms[1]
    widget = item["stain_revision"].as_widget()
    assert 'value="selection-changed" selected' in widget
    assert "Request changed, reselect or clear" in widget
    assert f'value="{previous}"' not in widget and "Old example request" not in widget
    assert not item.errors and not form["receipt_shown"].value() and not form["party_shown"].value()
    if redraw_action == "add_outside_item":
        data["outside-item-TOTAL_FORMS"] = "5"
        data["outside-item-4-DELETE"] = "on"

    invalid = client.post(url, {**review, **data, stain_field: "selection-changed"})
    form = invalid.context["form"]
    item = invalid.context["outside_items"].forms[1]
    assert not form["receipt_shown"].value() and not form["party_shown"].value()
    assert item.errors["stain_revision"] == [
        "The request changed. Reselect a stain or clear the request."
    ]
    assert item.fields["stain_revision"].widget.attrs["autofocus"]
    assert b"Reviewed outside receipt" not in invalid.content

    selected = stain.revisions.latest("sequence").pk if reselect else None
    data[stain_field] = selected or ""
    changed = client.post(url, {**review, **data})
    next_review = confirmed(changed, data)
    assert next_review["receipt_shown"] != review["receipt_shown"]
    assert not Case.objects.exists()
    assert client.post(url, next_review).status_code == 302
    assert ReceiptLine.objects.get(sequence=2).slide.stain_revision_id == selected


def test_unavailable_group_catalog_choice_stays_visible(client, accessioner, posted, punch):
    client.force_login(accessioner)
    url, data = posted
    punch.is_active = False
    punch.save(update_fields=["is_active"])
    data["outside-group-1-procedure"] = punch.pk

    redraw = client.post(url, {**data, "add_outside_item": "1"})
    form = redraw.context["formset"].forms[1]
    widget = form["procedure"].as_widget()
    assert 'value="selection-changed" selected' in widget
    assert punch.name not in widget and not form.errors

    result = client.post(url, {**data, "outside-group-1-procedure": "selection-changed"})
    assert result.context["formset"].forms[1].errors["procedure"] == [
        "Reselect a current option or clear the selection."
    ]
    assert b"Reviewed outside receipt" not in result.content
    assert not Case.objects.exists()


@pytest.mark.parametrize("redraw", [False, True], ids=["review", "redraw"])
def test_group_catalog_queries_are_bounded(client, accessioner, posted, punch, formalin, redraw):
    client.force_login(accessioner)
    url, receipt = posted
    counts = []
    for count in (2, 80):
        data = {
            **receipt,
            "outside-group-TOTAL_FORMS": str(count),
            "outside-item-TOTAL_FORMS": str(count),
        }
        for index in range(count):
            data.update(
                {
                    f"outside-group-{index}-procedure": punch.pk,
                    f"outside-group-{index}-fixative": formalin.pk,
                    f"outside-item-{index}-part_sequence": str(index + 1),
                    f"outside-item-{index}-kind": "tissue",
                    f"outside-item-{index}-unmarked": "on",
                    f"outside-item-{index}-parent_key": "",
                    f"outside-item-{index}-marking": "",
                }
            )
        if redraw:
            data["add_outside_item"] = "1"
        with CaptureQueriesContext(connection) as queries:
            result = client.post(url, data)
        assert result.status_code == 200
        assert (b"Reviewed outside receipt" in result.content) == (not redraw)
        group = result.context["formset"].forms[-1]
        assert group["procedure"].value() == str(punch.pk)
        assert group["fixative"].value() == str(formalin.pk)
        counts.append(
            [
                sum(f'FROM "{table}"' in query["sql"] for query in queries)
                for table in ("catalog_procedure", "catalog_fixative")
            ]
        )
    assert counts == [[1, 1], [1, 1]]


def test_invalid_group_unmarked_and_exact_reference_keep_their_input(client, accessioner, posted):
    client.force_login(accessioner)
    url, data = posted
    data["submitter_reference"] = " " + REFERENCE
    invalid = client.post(url, data)
    assert "Remove spaces before or after" in str(invalid.context["form"].errors)
    data["submitter_reference"] = REFERENCE
    data["outside-item-1-part_sequence"] = "2"
    invalid = client.post(url, data)
    assert "Choose a block in this group" in str(invalid.context["outside_items"].forms[1].errors)
    data["outside-item-1-part_sequence"] = "1"
    data["outside-item-1-unmarked"] = ""
    invalid = client.post(url, data)
    assert "Enter the marking or confirm" in str(invalid.context["outside_items"].forms[1].errors)
    assert invalid.context["form"]["diagnosis"].value() == DIAGNOSIS
    assert not Case.objects.exists()


def test_duplicate_patient_confirmation_keeps_the_outside_roster(
    client, accessioner, posted, patient, mrn, female
):
    add_identifier(
        actor=accessioner,
        patient_id=patient.pk,
        scheme=mrn.pk,
        issuer="Example archive",
        value="EX-ALT-29",
    )
    client.force_login(accessioner)
    url, data = posted
    data.update(
        patient_mode="new",
        sex=female.pk,
        family_name="Example",
        identifier_scheme=mrn.pk,
        identifier_issuer="Example archive",
        identifier_value="EX-ALT-29",
    )
    result = client.post(url, confirmed(client.post(url, data), data))
    assert b"This is a different patient" in result.content
    assert not Case.objects.exists()
    data["confirm_duplicates_offered"] = result.context["form"][
        "confirm_duplicates_offered"
    ].value()
    data["confirm_duplicates"] = "on"
    final = client.post(url, confirmed(client.post(url, data), data))
    assert final.status_code == 302, final.context["form"].errors if final.context else ""
    assert ReceiptLine.objects.count() == 4
    commit_checks()


def page_paths(case):
    pk = case.pk
    line = ReceiptLine.objects.get(consultation_id=pk)
    revision = ReceiptRevision.objects.get(line=line)
    return {
        "detail": reverse("cases:detail", args=[pk]),
        "source": reverse("cases:consultation-source", args=[pk]),
        "item": reverse("cases:consultation-receipt", args=[pk, line.pk]),
        "reveal": reverse("cases:consultation-reveal-receipt", args=[pk, revision.pk, "marking"]),
        "correct_source": reverse("cases:consultation-correct-source", args=[pk]),
        "correct_item": reverse("cases:consultation-correct-receipt", args=[pk, line.pk]),
    }


@pytest.mark.confirmation
def test_history_reveal_and_corrections_respect_role_and_no_store(
    client, outside, accessioner, viewer_accessioner, billing, make_user, clinic
):
    paths = page_paths(outside)
    portal = make_user("outside-portal", client=clinic)
    for actor in (portal, billing, accessioner, viewer_accessioner):
        client.force_login(actor)
        for key in ("detail", "source", "item"):
            result = client.get(paths[key])
            assert result.status_code == (403 if actor == portal else 200)
            assert MARKING.encode() not in result.content
            assert "no-store" in result["Cache-Control"]
        assert client.get(paths["correct_source"]).status_code == (
            200 if actor in (accessioner, viewer_accessioner) else 403
        )
        assert client.get(paths["correct_item"]).status_code == (
            200 if actor == viewer_accessioner else 403
        )
    old_label = reverse("cases:container-label", args=[outside.pk, outside.parts.get().pk])
    assert client.post(old_label).status_code == 404
    result = client.get(paths["source"])
    assert b"Original outside diagnosis" in result.content and REFERENCE.encode() in result.content
    revision = ReceiptRevision.objects.get()
    assert AccessRecord.objects.filter(
        kind=AccessKind.HISTORY,
        object_type="consultations.receiptrevision",
        object_id=str(revision.pk),
        patient_at_read_id=outside.patient_id,
    ).exists()
    assert client.post(paths["reveal"]).status_code == 200
    assert MARKING.encode() in client.post(paths["reveal"], HTTP_HX_REQUEST="true").content
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    response = client.post(paths["reveal"], HTTP_HX_REQUEST="true")
    assert response.status_code == 204 and MARKING.encode() not in response.content


def test_source_and_wording_history_are_append_only(client, outside, viewer_accessioner):
    client.force_login(viewer_accessioner)
    paths = page_paths(outside)
    source = client.get(paths["correct_source"]).context["form"]
    new = Clinician.objects.create(family_name="Sample", given_names="Ira")
    site = ClientSite.objects.create(client=outside.client, code="OTHER", name="Other site")
    ClinicianAffiliation.objects.create(client=outside.client, clinician=new, site=site)
    data = {
        "shown": source["shown"].value(),
        "party_shown": source["party_shown"].value(),
        "ordering_clinician": new.pk,
        "site": site.pk,
        "submitter_reference": "EX-002",
        "diagnosis": "  Corrected outside wording.  ",
        "reason": "Compared with the original request.",
    }
    reviewed = client.post(paths["correct_source"], data)
    assert b"Review the selected site" in reviewed.content
    data["party_shown"] = reviewed.context["form"]["party_shown"].value()
    assert client.post(paths["correct_source"], data).url == paths["source"]
    assert client.post(paths["correct_source"], data).status_code == 200
    history = client.get(paths["source"])
    assert reviewed.content.count(b'name="shown"') == 1
    assert reviewed.content.count(b'name="party_shown"') == 1
    assert b"Corrected outside transcription" in history.content and b"Ira" in history.content
    assert REFERENCE.encode() in history.content and b"EX-002" in history.content
    row = client.get(paths["correct_item"])
    assert MARKING.encode() not in row.content
    assert row.content.count(b'name="shown"') == 1
    edit = {
        "shown": row.context["form"]["shown"].value(),
        "unmarked": "on",
        "description": "  Updated outside description  ",
        "reason": "Reviewed the received wording.",
    }
    assert client.post(paths["correct_item"], edit).url == paths["item"]
    stale = client.post(paths["correct_item"], edit)
    assert b"The consultation changed." in stale.content
    assert b"Updated outside description" in stale.content
    latest = ReceiptRevision.objects.latest("sequence")
    assert latest.unmarked and latest.description == edit["description"]
    assert latest.previous.marking == MARKING
    assert b"Updated outside description" not in client.get(paths["item"]).content
    commit_checks()


def test_opening_an_outside_part_never_confirms_a_reveal(client, outside, viewer_accessioner):
    RevealConfirmationRule.objects.update_or_create(
        pk=1, defaults={"first_reveal": True, "revision": 1}
    )
    client.force_login(viewer_accessioner)
    path = reverse("cases:correct-part", args=[outside.pk, outside.parts.get().pk])
    page = client.get(path)
    assert page.status_code == 200 and "container_label" not in page.context["form"].fields
    assert reveal_confirmation.SESSION_KEY not in client.session
    assert not AccessRecord.objects.filter(kind=AccessKind.REVEALED).exists()


def test_ordinary_corrections_keep_consultation_receipt_and_accept_empty_parts(
    client, outside, viewer_accessioner
):
    client.force_login(viewer_accessioner)
    pk = outside.pk
    path = reverse("cases:correct", args=[pk])
    page = client.get(path)
    assert all(
        page.context["form"].fields[name].disabled
        for name in (
            "site",
            "ordering_clinician",
            "submitter_reference",
            "received_by",
            "received_at",
        )
    )
    original_receipt = outside.received_at
    result = client.post(
        path,
        details(
            outside,
            by=viewer_accessioner,
            submitter_reference="DO NOT OVERWRITE",
            received_at="2000-01-02T10:30",
            requisition_codes="EXAMPLE",
        ),
    )
    assert result.status_code == 302, result.context["form"].errors if result.context else ""
    outside.refresh_from_db()
    assert outside.received_at == original_receipt and outside.submitter_reference == REFERENCE
    part = outside.parts.get()
    path = reverse("cases:correct-part", args=[pk, part.pk])
    page = client.get(path)
    assert "container_label" not in page.context["form"].fields
    assert "containers" not in page.context["form"].fields
    post = part_details(part, by=viewer_accessioner, site_text="Synthetic supplied source")
    post["shown"] = page.context["form"]["shown"].value()
    result = client.post(path, {key: value for key, value in post.items() if value is not None})
    assert result.status_code == 302, result.context["form"].errors if result.context else ""
    part.refresh_from_db()
    assert part.containers is part.procedure is part.fixative is None
    assert part.site_text == "Synthetic supplied source"
    assert CaseCorrection.objects.count() == 2
    commit_checks()


def test_cancelled_case_preserves_original_evidence_without_correction(
    client, outside, accessioner
):
    client.force_login(accessioner)
    cancel(accessioner, outside)
    paths = page_paths(outside)
    assert client.get(paths["source"]).status_code == 200
    assert client.get(paths["item"]).status_code == 200
    assert client.get(paths["correct_source"]).status_code == 404
    assert client.get(paths["correct_item"]).status_code == 403
