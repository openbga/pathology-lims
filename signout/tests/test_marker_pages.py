"""The two marker editors and draft-only pages through their HTTP entry points."""

import pytest
from django.urls import reverse

from cases.status import status_of
from cases.tests.issued import cancel_case
from core.models import AccessCapacity, AccessKind, AccessRecord, AuditEvent
from histology.microtomy import Cut, cut_slides
from histology.status import IN_HISTOLOGY
from histology.tests.test_staining_services import reject
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.conftest import slide_case as slide_case
from reports.tests.further_addenda import issue
from reports.tests.test_marker_issuance import VALUES, ordinary, record
from reports.tests.test_marker_issuance import choice as choice
from reports.tests.test_marker_issuance import followup as followup
from reports.tests.test_marker_issuance import ready as ready
from reports.tests.test_marker_issuance import stain as stain
from signout.marker_values import NARRATIVE_MAX, REASON_MAX
from signout.models import MarkerResultRevision
from signout.services import assign_case
from signout.tests.test_diagnosis_queries import queries

pytestmark = pytest.mark.django_db


def page(case, slide):
    return reverse("signout:marker-slide", args=[case.pk, slide.pk])


def review(case):
    return reverse("signout:case", args=[case.pk])


def preview(case):
    return reverse("signout:preview", args=[case.pk])


def submit(response, **values):
    form = response.context["form"]
    return {"token": form["token"].value(), "intent": form["intent"].value(), **values}


def assign(supervisor, case, pathologist):
    return assign_case(
        actor=supervisor,
        case_id=case.pk,
        pathologist=pathologist.pk,
        seen=case.assignments.get(replaced_by__isnull=True).pk,
        reason="Synthetic handover.",
    )


def test_draft_editor_preserves_exact_values_and_keeps_attributable_history(
    client, ready, choice, supervisor, pathologist
):
    case, slide = ready
    url = page(case, slide)
    assign(supervisor, case, pathologist)
    client.force_login(pathologist)  # Drafting does not require permission to sign.
    initial = client.get(review(case))
    assert b"No result recorded" in initial.content and url.encode() in initial.content
    opened = client.get(url, headers={"X-VR-Form": "1"})
    assert opened.status_code == 200 and opened.context["form_dialog"]
    assert "no-store" in opened.headers["Cache-Control"] and b"data-vr-kept" not in opened.content
    assert b"Example one" in opened.content
    assert b"Internal example supplier" not in opened.content
    read = AccessRecord.objects.get(kind=AccessKind.HISTORY, account=pathologist)
    assert read.capacity == AccessCapacity.LABORATORY
    assert read.object_id == str(case.pk) and read.patient_at_read_id == case.patient_id

    values = VALUES | {"choice_revision_id": str(choice.pk)}
    response = client.post(url, submit(opened, **values), headers={"X-VR-Form": "1"})
    assert response.status_code == 204 and response["HX-Redirect"] == review(case)
    recorded = MarkerResultRevision.objects.get()
    assert (recorded.intensity, recorded.proportion) == ("+0.00", "-0012.340000")
    assert recorded.recorded_by_id == pathologist.pk and recorded.choice_revision_id == choice.pk
    assert recorded.slide_id == slide.pk and recorded.target_id is None
    body = client.get(preview(case)).content
    assert b"+0.00 example units" in body and b"-0012.340000 other units" in body
    assert b"vr-disclosure" not in body and url.encode() not in body

    editor = client.get(url)
    assert editor.context["form"]["intensity"].value() == "+0.00"
    corrected = values | {"narrative": "Synthetic corrected wording.", "intensity": "0"}
    refused = client.post(url, submit(editor, **corrected))
    assert refused.status_code == 422 and "reason" in refused.context["form"].errors
    reason = "Synthetic correction reason."
    saved = client.post(url, submit(editor, **corrected, reason=reason))
    assert saved.status_code == 302 and saved.url == review(case)
    newest = recorded.successor
    assert newest.intensity == "0" and newest.number == 2 and newest.reason == reason
    assert corrected["narrative"].encode() in client.get(preview(case)).content
    assert VALUES["narrative"].encode() not in client.get(preview(case)).content

    withdrawal_url = f"{url}?withdraw=1"
    withdrawing = client.get(withdrawal_url)
    assert withdrawing.status_code == 200
    assert list(withdrawing.context["form"].fields) == ["token", "intent", "reason"]
    wrong_action = client.post(withdrawal_url, submit(client.get(url), reason="Wrong action."))
    assert wrong_action.status_code == 409 and b"Wrong action." not in wrong_action.content
    assert client.post(f"{withdrawal_url}&withdraw=1", submit(withdrawing)).status_code == 404
    withdrawal = client.post(withdrawal_url, submit(withdrawing, reason="Synthetic withdrawal."))
    assert withdrawal.status_code == 302 and withdrawal.url == review(case)
    body = client.get(review(case)).content
    for value in ("Result withdrawn", reason, "Synthetic withdrawal.", recorded.recorder):
        assert value.encode() in body
    assert b'id="marker-results-heading"' not in client.get(preview(case)).content
    assert client.get(withdrawal_url).status_code == 404
    assert client.get(url).context["form"].fields["reason"].required
    assert list(
        AuditEvent.objects.filter(action__startswith="marker.")
        .order_by("occurred_at")
        .values_list("action", flat=True)
    ) == ["marker.recorded", "marker.changed", "marker.withdrawn"]


def test_validation_retains_values_only_while_the_same_editor_is_available(
    client, ready, signer, supervisor, pathologist_two
):
    case, slide = ready
    url = page(case, slide)
    client.force_login(signer)
    opened = client.get(url)
    text = "Synthetic input waiting for validation."
    typed = submit(opened, narrative=text, intensity="0", proportion_unit="unit without value")
    invalid = client.post(url, typed)
    assert invalid.status_code == 422 and text.encode() in invalid.content
    assert invalid.context["form"].errors["proportion_unit"] == ["Enter a value for this unit."]
    too_precise = client.post(url, submit(opened, narrative=text, proportion="+0.1234567"))
    assert too_precise.status_code == 422 and "proportion" in too_precise.context["form"].errors
    assert too_precise.context["form"]["proportion"].value() == "+0.1234567"
    missing = client.post(url, submit(opened))
    assert missing.status_code == 422 and "narrative" in missing.context["form"].errors
    bad_choice = client.post(url, submit(opened, choice_revision_id="9" * 19))
    assert (
        bad_choice.status_code == 422 and "choice_revision_id" in bad_choice.context["form"].errors
    )

    assign(supervisor, case, pathologist_two)
    stale = client.post(url, typed, headers={"X-VR-Form": "1"})
    assert stale.status_code == 409 and stale.context["form_dialog"]
    assert b"Nothing was saved" in stale.content and b"data-vr-form-input-cleared" in stale.content
    assert text.encode() not in stale.content and typed["token"].encode() not in stale.content
    assert not MarkerResultRevision.objects.exists()
    assert client.get(url).status_code == 404
    client.force_login(pathologist_two)
    assert client.get(url).status_code == 200


def test_multiline_results_and_reasons_count_browser_line_breaks_once(client, ready, signer):
    case, slide = ready
    url = page(case, slide)
    client.force_login(signer)
    narrative = "N" * (NARRATIVE_MAX - 2) + "\r\nN"
    reason = "R" * (REASON_MAX - 2) + "\r\nR"

    def refuse(address, opened, field, **values):
        response = client.post(address, submit(opened, **values))
        assert response.status_code == 422
        (error,) = response.context["form"].errors.as_data()[field]
        assert error.code == "max_length"

    opened = client.get(url)
    refuse(url, opened, "narrative", narrative=narrative + "N")
    assert not MarkerResultRevision.objects.exists()
    assert client.post(url, submit(opened, narrative=narrative)).url == review(case)
    original = MarkerResultRevision.objects.get()
    assert original.narrative == narrative.replace("\r\n", "\n")
    assert len(original.narrative) == NARRATIVE_MAX

    opened = client.get(url)
    correction = {"narrative": "Synthetic correction."}
    refuse(url, opened, "reason", reason=reason + "R", **correction)
    assert MarkerResultRevision.objects.count() == 1
    assert client.post(url, submit(opened, reason=reason, **correction)).url == review(case)
    corrected = original.successor
    assert corrected.reason == reason.replace("\r\n", "\n")
    assert len(corrected.reason) == REASON_MAX

    withdrawal_url = f"{url}?withdraw=1"
    opened = client.get(withdrawal_url)
    refuse(withdrawal_url, opened, "reason", reason=reason + "R")
    assert MarkerResultRevision.objects.count() == 2
    assert client.post(withdrawal_url, submit(opened, reason=reason)).url == review(case)
    withdrawn = corrected.successor
    assert withdrawn.withdrawn and withdrawn.reason == corrected.reason


def test_draft_readers_can_see_excluded_results_but_cannot_reopen_a_rejected_output(
    client, ready, signer, supervisor, histotechnologist
):
    case, slide = ready
    url = page(case, slide)
    client.force_login(signer)
    opened = client.get(url)
    client.post(url, submit(opened, **VALUES))
    before_rejection = client.get(url)
    reject(histotechnologist, case, slide, to_cut_again=False, reason="Synthetic rejection.")
    stale = client.post(url, submit(before_rejection, narrative="Synthetic stale note."))
    assert stale.status_code == 409 and b"Synthetic stale note." not in stale.content
    body = client.get(review(case)).content
    assert b"Slide rejected." in body and b"Marker history" in body
    assert VALUES["narrative"].encode() in body and url.encode() not in body
    assert b'id="marker-results-heading"' not in client.get(preview(case)).content
    assert client.get(url).status_code == 404

    client.force_login(supervisor)
    body = client.get(review(case)).content
    assert b"Marker history" in body and VALUES["narrative"].encode() in body
    assert client.get(url).status_code == 404
    client.force_login(histotechnologist)
    body = client.get(review(case)).content
    assert b'id="marker-results-heading"' not in body
    assert VALUES["narrative"].encode() not in body
    assert client.get(preview(case)).status_code == 403
    assert client.get(url).status_code == 404
    assert MarkerResultRevision.objects.count() == 1


def test_cancelled_case_has_scoped_history_only(client, ready, signer, accessioner, pathologist):
    case, slide = ready
    client.force_login(signer)
    url = page(case, slide)
    client.post(url, submit(client.get(url), **VALUES))
    cancel_case(actor=accessioner, case_id=case.pk, reason="Synthetic case cancelled.")
    closed = reverse("cases:detail", args=[case.pk])
    client.force_login(pathologist)
    readable = client.get(closed)
    assert readable.status_code == 200 and b"Case cancelled." in readable.content
    assert VALUES["narrative"].encode() in readable.content
    assert b"Marker history" in readable.content and url.encode() not in readable.content
    assert client.get(review(case)).status_code == 404 and client.get(url).status_code == 404
    assert AccessRecord.objects.filter(
        account=pathologist, patient_at_read_id=case.patient_id
    ).exists()
    client.force_login(accessioner)
    denied = client.get(closed).content
    assert b'id="marker-results-heading"' not in denied
    assert VALUES["narrative"].encode() not in denied


@pytest.mark.usefixtures("synthetic_pdf")
def test_signed_editor_uses_the_exact_completion_and_current_target(
    client, followup, signer, pathologist, ready_case
):
    case, target, completion = followup
    url = reverse("signout:marker-completion", args=[case.pk, completion.pk])
    client.force_login(pathologist)
    assert client.get(url).status_code == 404  # No signing grant.
    client.force_login(signer)
    assert (
        client.get(
            reverse("signout:marker-completion", args=[ready_case.pk, completion.pk])
        ).status_code
        == 404
    )
    opened = client.get(url)
    assert opened.status_code == 200 and completion.output.encode() in opened.content
    assert b"Dermatofibroma" not in opened.content and b"Patient name" not in opened.content
    assert url.encode() not in client.get(review(case)).content
    assert not AccessRecord.objects.filter(object_type="reports.reportversion").exists()

    successor = amendment(signer, case, target)
    stale = client.post(url, submit(opened, narrative="Synthetic text before replacement."))
    assert stale.status_code == 409 and b"Synthetic text before replacement." not in stale.content
    assert not MarkerResultRevision.objects.exists()
    current = client.get(url)
    addendum_url = reverse(
        "reports:add_addendum", args=[successor.number], query={"completion": completion.pk}
    )
    assert current.context["cancel_url"] == addendum_url
    response = client.post(url, submit(current, **VALUES))
    assert response.status_code == 302 and response.url == addendum_url
    draft = MarkerResultRevision.objects.get()
    assert draft.completion_id == completion.pk and draft.target_id == successor.pk
    assert VALUES["narrative"].encode() not in client.get(review(case)).content
    withdrawal_url = f"{url}?withdraw=1"
    withdrawal = client.get(withdrawal_url)
    withdrawn = client.post(
        withdrawal_url, submit(withdrawal, reason="Synthetic signed withdrawal.")
    )
    assert withdrawn.status_code == 302 and withdrawn.url == addendum_url
    reopened = client.get(url)
    assert (
        b"Marker history" in reopened.content
        and b"Synthetic signed withdrawal." in reopened.content
    )
    assert reopened.context["form"]["narrative"].value() is None
    assert (
        client.post(url, submit(reopened, **VALUES, reason="Synthetic fresh review.")).url
        == addendum_url
    )
    latest = client.get(url)
    issue(signer, case, successor, completion.pk)
    assert client.get(url).status_code == 404
    post_issue = client.post(url, submit(latest, narrative="Synthetic text after issuance."))
    assert (
        post_issue.status_code == 409
        and b"Synthetic text after issuance." not in post_issue.content
    )
    assert MarkerResultRevision.objects.count() == 3


def test_recorded_marker_outputs_have_a_fixed_query_count(
    client, ready, signer, stain, histotechnologist
):
    case, slide = ready
    client.force_login(signer)
    record(signer, case, slide_id=slide.pk, **VALUES)
    small, _ = queries(client, review(case))
    for number in range(2, 11):
        second = ordinary(histotechnologist, case, slide, stain)
        record(signer, case, slide_id=second.pk, narrative=f"Synthetic marker result {number}.")
    large, response = queries(client, review(case))
    assert small == large, (small, large)
    assert len(response.context["marker_rows"]) == 10
    assert b"Synthetic marker result 10." in response.content


def test_a_checked_output_can_be_recorded_while_another_slide_awaits_staining(
    client, ready, signer, stain, histotechnologist
):
    case, checked = ready
    (unchecked,) = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(checked.block_id, checked.number + 1, 1)],
        kind="initial",
        stain=stain.pk,
    )
    assert status_of(signer, case.pk) == IN_HISTOLOGY
    client.force_login(signer)
    url = page(case, checked)
    body = client.get(review(case)).content
    assert url.encode() in body
    assert client.get(page(case, unchecked)).status_code == 404
    assert client.post(url, submit(client.get(url), **VALUES)).url == review(case)
    assert MarkerResultRevision.objects.get().slide_id == checked.pk
