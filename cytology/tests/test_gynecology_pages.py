"""Gynecologic history on the authorized staff record and correction surface."""

from dataclasses import replace

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from cases.selectors import case_facts
from cases.tests.test_correction_services import cancel
from core.models import AccessKind, AccessRecord
from cytology import gynecology_views
from cytology.gynecology import history_for_case
from cytology.models import GynecologyHistory, GynecologyWorkflow
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.tests.helpers import accession_case
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

from .test_gynecology_history import gynecology_case as gynecology_case

pytestmark = pytest.mark.django_db

ROUTE = "cytology:gynecology-history"


def opening(client, case):
    page = client.get(reverse(ROUTE, args=[case.pk]))
    assert page.status_code == 200
    return page


def current_data(page):
    form = page.context["form"]
    other = page.context["other_history"]
    return {
        **{field.html_name: field.value() or "" for field in form},
        **{field.html_name: field.value() for field in other.management_form},
        **{field.html_name: field.value() or "" for row in other for field in row},
    }


def reads(case):
    return AccessRecord.objects.filter(
        kind=AccessKind.RECORD, object_type="cases.case", object_id=str(case.pk)
    ).order_by("pk")


def test_case_toc_links_only_to_a_rendered_gynecologic_history_panel(
    client, accessioner, gynecology_case, accession_args
):
    client.force_login(accessioner)
    anchor = ("gynecologic-history-heading", "Gynecologic history")
    page = client.get(reverse("cases:detail", args=[gynecology_case.pk]))
    order = [name for name, _label in page.context["toc"]]
    assert order[order.index(anchor[0]) - 1 : order.index(anchor[0]) + 2] == [
        "oral-request",
        anchor[0],
        "requisition-files-heading",
    ]
    assert page.context["toc"].count(anchor) == 1
    assert page.content.count(b'href="#gynecologic-history-heading"') == 1
    assert page.content.count(b'id="gynecologic-history-heading"') == 1

    ordinary_case = accession_case(actor=accessioner, **accession_args())
    ordinary = client.get(reverse("cases:detail", args=[ordinary_case.pk]))
    assert anchor not in ordinary.context["toc"]
    assert b"gynecologic-history-heading" not in ordinary.content


def test_staff_history_shows_original_and_correction_once(
    client, accessioner, supervisor, gynecology_case, patient
):
    case = gynecology_case
    case_url = reverse("cases:detail", args=[case.pk])
    edit_url = reverse(ROUTE, args=[case.pk])
    client.force_login(accessioner)
    case_page = client.get(case_url)
    assert b"No gynecologic history recorded." in case_page.content
    assert b"Record gynecologic history" in case_page.content
    assert len(reads(case)) == 1

    page = opening(client, case)
    assert "no-store" in page["Cache-Control"] and "X-VR-Form" in page["Vary"]
    assert b"data-vr-kept-fields" not in page.content
    assert patient.number.encode() not in page.content
    assert reads(case).last().patient_at_read_id == patient.pk
    for name in ("last_menstrual_period", "prior_abnormal_reports", "treatment"):
        assert page.context["form"][name].value() in (None, "")
    assert "reason" not in page.context["form"].fields
    assert client.head(edit_url).status_code == 200
    assert len(reads(case)) == 2

    first, second = case.parts.order_by("sequence")
    long_answer = "a" * 1998 + "\r\nb"
    data = current_data(page) | {
        "prior_abnormal_reports": "No",
        "adjunct_tests": long_answer,
        f"preparation_{first.pk}": "smear",
        f"preparation_{second.pk}": "liquid_based",
        "other-history-0-label": "Example answer",
    }
    assert client.post(edit_url, data).url == case_url
    assert len(reads(case)) == 2  # The redirect shows no answers.
    initial = GynecologyHistory.objects.get(case=case)
    assert initial.adjunct_tests == long_answer.replace("\r\n", "\n")

    client.force_login(supervisor)
    page = opening(client, case)
    updated = current_data(page) | {"treatment": "Supplied later"}
    invalid = client.post(edit_url, updated, HTTP_X_VR_FORM="1")
    assert invalid.status_code == 200
    assert invalid.context["form"].has_error("reason", "required")
    assert b"Supplied later" in invalid.content
    assert invalid.context["form"]["treatment"].value() == updated["treatment"]

    correction = client.post(
        edit_url, updated | {"reason": "The clinic supplied an answer."}, HTTP_X_VR_FORM="1"
    )
    assert correction.status_code == 204 and correction["HX-Redirect"].startswith(case_url)
    assert len(reads(case)) == 4
    case_page = client.get(case_url)
    html = case_page.content
    for label in (
        b"Correct gynecologic history",
        b"Earlier gynecologic history",
        b"Original entry",
        b"Source one",
        b"Source two",
        b"Conventional",
        b"Liquid-based",
        b'<dd class="vr-verbatim">No</dd>',
        b"Unanswered",
        b"Supplied later",
        b"accessioner",
    ):
        assert label in html
    assert html.count(b"The clinic supplied an answer.") == 1
    assert b"Supplied later" not in client.get(reverse("cases:list")).content
    assert len(reads(case)) == 5 and reads(case).last().patient_at_read_id == patient.pk
    assert GynecologyHistory.objects.latest("number").previous == initial


def test_history_form_adds_fields_without_saving_and_preserves_invalid_input(
    client, accessioner, gynecology_case
):
    case = gynecology_case
    client.force_login(accessioner)
    edit_url = reverse(ROUTE, args=[case.pk])
    data = current_data(opening(client, case)) | {
        "last_menstrual_period": "Example words",
        "other-history-0-value": "Text without a label.",
        "add_history": "1",
    }
    added = client.post(edit_url, data)
    assert added.status_code == 200 and "no-store" in added["Cache-Control"]
    assert not added.context["form"].errors
    assert len(added.context["other_history"].forms) == 2
    assert added.context["other_history"].forms[0]["value"].value() == data["other-history-0-value"]
    assert added.context["form"]["last_menstrual_period"].value() == "Example words"
    assert not GynecologyHistory.objects.filter(case=case).exists()

    details = current_data(added) | {
        **{f"preparation_{part.pk}": "smear" for part in case.parts.all()},
    }
    history_only = client.post(edit_url, details)
    assert not history_only.context["form"].errors
    assert b"Check the history fields below." in history_only.content
    assert b'role="alert"' in history_only.content
    assert b"Give the history field a label." in history_only.content
    assert b"Text without a label." in history_only.content

    refused = client.post(edit_url, details | {"adjunct_tests": "a" * 2000 + "\r\nb"})
    assert refused.context["form"].has_error("adjunct_tests", "max_length")
    assert refused.context["form"]["last_menstrual_period"].value() == "Example words"
    assert refused.context["other_history"].forms[0].has_error("label")
    assert not GynecologyHistory.objects.filter(case=case).exists()


def test_routes_scope_and_post_redraw_recheck(
    client, accessioner, billing, make_user, clinic, accession_args, gynecology_case, monkeypatch
):
    case = gynecology_case
    other_case = accession_case(actor=accessioner, **accession_args())
    edit_url = reverse(ROUTE, args=[case.pk])
    case_url = reverse("cases:detail", args=[case.pk])
    client.force_login(accessioner)
    assert client.get(reverse(ROUTE, args=[other_case.pk])).status_code == 404
    assert not reads(other_case).exists()
    data = current_data(opening(client, case)) | {
        "treatment": "New private answer",
        **{f"preparation_{part.pk}": "smear" for part in case.parts.all()},
    }

    client.force_login(billing)
    page = client.get(case_url)
    assert b"Gynecologic history" in page.content
    assert edit_url.encode() not in page.content
    assert client.get(edit_url).status_code == 403
    assert reads(case).filter(account=billing).count() == 1
    portal = make_user("scope-portal", client=clinic)
    client.force_login(portal)
    assert client.get(case_url).status_code == 403
    assert client.get(edit_url).status_code == 403
    assert client.post(edit_url, data).status_code == 403
    assert not reads(case).filter(account=portal).exists()

    def revoked(**kwargs):
        accessioner.groups.clear()
        raise ValidationError("Unavailable.")

    client.force_login(accessioner)
    monkeypatch.setattr(gynecology_views, "record_history", revoked)
    refused = client.post(edit_url, data, HTTP_X_VR_FORM="1")
    assert refused.status_code == 403 and refused["HX-Redirect"] == edit_url
    assert b"New private answer" not in refused.content
    assert reads(case).filter(account=accessioner).count() == 1


def test_stale_patient_rejected_part_and_closure(
    client, accessioner, supervisor, gynecology_case, other_patient, reason
):
    case = gynecology_case
    client.force_login(accessioner)
    edit_url = reverse(ROUTE, args=[case.pk])
    data = current_data(opening(client, case)) | {
        "treatment": "Superseded input",
        **{f"preparation_{part.pk}": "smear" for part in case.parts.all()},
    }
    assert client.post(edit_url, data).status_code == 302
    assert client.post(edit_url, data).status_code == 409

    before = current_data(opening(client, case))
    move(supervisor, case.pk, other_patient)
    stale = client.post(edit_url, before | {"treatment": "Old patient answer"})
    assert stale.status_code == 409 and b"Old patient answer" not in stale.content
    assert stale.context["form"] is None
    assert reads(case).last().patient_at_read_id == other_patient.pk

    part = case.parts.order_by("sequence").first()
    issue = raised(accessioner, case, reason, part)
    decided(accessioner, issue, "reject", reviewed_material=True)
    page = opening(client, case)
    assert b"A rejected part keeps its preparation." in page.content
    assert f"preparation_{part.pk}" not in page.context["form"].fields
    data = current_data(page) | {"treatment": "Later answer", "reason": "Supplied later."}
    assert (
        client.post(edit_url, data | {f"preparation_{part.pk}": "liquid_based"}).status_code == 409
    )
    assert client.post(edit_url, data).status_code == 302
    assert history_for_case(accessioner, case.pk).current.preparations[part.pk] == "smear"

    before = current_data(opening(client, case))
    cancel(accessioner, case)
    stale = client.post(edit_url, before | {"treatment": "No longer writable"})
    assert stale.status_code == 409 and b"No longer writable" not in stale.content
    assert b"The case is closed." in stale.content
    closed = opening(client, case)
    assert closed.context["form"] is None
    page = client.get(reverse("cases:detail", args=[case.pk]))
    assert b"Later answer" in page.content
    assert edit_url.encode() not in page.content
    assert GynecologyHistory.objects.filter(case=case).count() == 2


def test_legacy_kind_does_not_offer_the_editor(
    client, accessioner, gynecology_case, django_assert_num_queries
):
    # A migration test proves the legacy marker boundary. Verify the UI dispatch uses
    # the immutable marker rather than consulting the case type.
    case = gynecology_case
    assert GynecologyWorkflow.objects.filter(case=case).exists()
    facts = case_facts(accessioner, case.pk, records=True)
    with django_assert_num_queries(0):
        assert (
            gynecology_views.case_panel(accessioner, replace(facts, gynecology_workflow=False))
            is None
        )


def test_partial_correction_cannot_clear_existing_answers(client, accessioner, gynecology_case):
    case = gynecology_case
    client.force_login(accessioner)
    edit_url = reverse(ROUTE, args=[case.pk])
    data = current_data(opening(client, case)) | {
        "biopsy": "Earlier synthetic answer.",
        "other-history-0-label": "Additional field",
        "other-history-0-value": "Earlier additional answer.",
        **{f"preparation_{part.pk}": "smear" for part in case.parts.all()},
    }
    assert client.post(edit_url, data).status_code == 302
    current = current_data(opening(client, case))

    added = client.post(edit_url, current | {"add_history": "1"})
    assert added.status_code == 200
    assert not added.context["form"].errors  # Adding a field needs no reason yet.
    assert len(added.context["other_history"].forms) == 3
    assert added.context["other_history"].forms[0]["value"].value() == "Earlier additional answer."

    corrected = current | {"reason": "The request was updated.", "treatment": "Updated."}
    for absent in ("biopsy", "other-history-0-value"):
        incomplete = corrected.copy()
        del incomplete[absent]
        blocked = client.post(edit_url, incomplete)
        assert (
            blocked.status_code == 409 and b"The form submission was incomplete." in blocked.content
        )
    rolled_back = {
        name: value for name, value in corrected.items() if not name.startswith("other-history-")
    } | {"other-history-INITIAL_FORMS": "0", "other-history-TOTAL_FORMS": "0"}
    assert client.post(edit_url, rolled_back).status_code == 409
    assert GynecologyHistory.objects.filter(case=case).count() == 1

    cleared = corrected | {
        "biopsy": "",
        "other-history-0-label": "",
        "other-history-0-value": "",
    }
    assert client.post(edit_url, cleared).status_code == 302
    saved = history_for_case(accessioner, case.pk)
    assert saved.current.biopsy == "" and saved.current.other_history == []
    assert saved.history[1].biopsy == "Earlier synthetic answer."
    assert saved.history[1].other_history[0]["value"] == "Earlier additional answer."


def test_correction_omits_selected_history_at_capacity_and_requires_both_text_keys(
    client, accessioner, gynecology_case
):
    case = gynecology_case
    client.force_login(accessioner)
    edit_url = reverse(ROUTE, args=[case.pk])
    original = [
        {"label": f"Example label {index}", "value": f"Example answer {index}"}
        for index in range(50)
    ]
    data = current_data(opening(client, case)) | {
        **{f"preparation_{part.pk}": "smear" for part in case.parts.all()},
        "other-history-TOTAL_FORMS": "50",
        **{
            f"other-history-{index}-{name}": value
            for index, row in enumerate(original)
            for name, value in row.items()
        },
    }
    assert client.post(edit_url, data).status_code == 302
    page = opening(client, case)
    assert not page.context["can_add_history"]
    assert page.content.count(b">Remove</label>") == 50

    invalid = current_data(page) | {
        "other-history-0-label": "",
        "other-history-0-DELETE": "on",
        "other-history-49-label": "",
    }
    missing_reason = client.post(edit_url, invalid)
    assert missing_reason.context["form"].has_error("reason", "required")
    assert not any(
        row.fields["label"].widget.attrs.get("autofocus")
        for row in missing_reason.context["other_history"].forms
    )

    invalid["reason"] = "Example correction"
    multiple_errors = client.post(edit_url, invalid | {"other-history-1-label": ""})
    assert [
        index
        for index, row in enumerate(multiple_errors.context["other_history"].forms)
        if row.fields["label"].widget.attrs.get("autofocus")
    ] == [1]

    last_error = client.post(edit_url, invalid)
    assert last_error.status_code == 200
    assert b"Check the history fields below." in last_error.content
    rows = last_error.context["other_history"].forms
    assert not rows[0].errors
    assert rows[49].errors["label"] == ["Give the history field a label."]
    assert [
        index for index, row in enumerate(rows) if row.fields["label"].widget.attrs.get("autofocus")
    ] == [49]
    assert rows[49]["value"].value() == original[49]["value"]

    correction = current_data(page) | {
        "reason": "Example correction",
        "other-history-49-label": "",
        "other-history-49-DELETE": "on",
    }
    missing_key = {
        key: value for key, value in correction.items() if key != "other-history-49-value"
    }
    assert client.post(edit_url, missing_key).status_code == 409
    assert client.post(edit_url, correction).status_code == 302
    history = history_for_case(accessioner, case.pk)
    assert history.current.other_history == original[:-1]
    assert history.history[1].other_history == original
