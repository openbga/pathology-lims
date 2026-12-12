"""Staff marker review on synthetic cases, including signers without a signed-body grant."""

import pytest
from django import forms
from django.urls import reverse

from catalog import services as setup
from core.models import AccessKind, AccessRecord, RevealConfirmationRule
from reports import services
from reports.marker_fields import CHOICE_CHANGED
from reports.models import AmendmentRevision, ReportVersion
from reports.tests import test_amendment_staff as corrections
from reports.tests import test_further_addendum_staff as additions
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import PASSWORD, sign
from reports.tests.further_addenda import RESULTS, TEXT, complete, issue
from reports.tests.test_addendum_staff import claim, report, start
from reports.tests.test_marker_issuance import REASON, REVISED, VALUES, completed, edit, record
from reports.tests.test_marker_issuance import choice as choice
from reports.tests.test_marker_issuance import ready as ready
from reports.tests.test_marker_issuance import stain as stain
from signout import markers
from signout.tests.test_review_diagnosis_round1_interface import content, descendants, main, panel

pytestmark = pytest.mark.django_db


def test_marker_entry_and_review_follow_only_this_unissued_completion(
    client, ready, signer, viewer_signer, histotechnologist, stain, choice, synthetic_pdf
):
    case, slide = ready
    shared = "Private earlier finding."
    record(signer, case, slide_id=slide.pk, narrative=shared)
    first = sign(signer, case)
    selected = completed(signer, histotechnologist, case, first, stain)
    other = completed(signer, histotechnologist, case, first, stain)
    ordinary = complete(signer, histotechnologist, case, first)
    record(signer, case, completion_id=other.pk, narrative="Different output.")
    url = additions.linked_url(first, selected)
    editor = reverse("signout:marker-completion", args=[case.pk, selected.pk])
    client.force_login(histotechnologist)
    assert client.get(url).status_code == 403
    client.force_login(signer)
    for other_url in (start(first.number), additions.linked_url(first, ordinary)):
        for page in (client.get(other_url), additions.review(client, other_url)):
            assert all(
                "/markers/completions/" not in dict(link.attributes).get("href", "")
                for link in descendants(main(page), "a")
            )
            assert shared not in content(main(page))
    empty = client.get(url)
    assert editor.encode() in empty.content and "No result recorded" in content(main(empty))
    initial = record(
        signer, case, completion_id=selected.pk, choice_revision_id=choice.pk, **VALUES
    )
    entry = client.get(url)
    assert f'href="{editor}" target="_blank" rel="noopener"' in entry.content.decode()
    assert "Correct marker result" in content(main(entry))
    assert additions.review(client, url, results="").context["form"].has_error("results")
    reviewed = additions.review(client, url)
    assert editor.encode() not in reviewed.content
    assert reviewed.context["preview"].results == selected.prefix + RESULTS
    assert reviewed.context["marker"] is None
    for response in (entry, reviewed):
        text = content(panel(response, "Addendum marker results"))
        for value in (initial.output, choice.name, VALUES["narrative"], "+0.00 example units"):
            assert value in text
        assert "no-store" in response["Cache-Control"]
        assert b"data-vr-forget-content" in response.content
        for excluded in (shared, "Different output.", stain.supplier, "data-vr-kept"):
            assert excluded not in response.content.decode()
        assert (
            AccessRecord.objects.filter(
                request_ref=response["X-Request-ID"],
                kind=AccessKind.HISTORY,
                patient_at_read_id=case.patient_id,
                object_type="cases.case",
            ).count()
            == 1
        )
    markers.withdraw_result(**edit(signer, case, completion_id=selected.pk), reason=REASON)
    stale = additions.confirm(client, url, claim(reviewed))
    assert services.ADDENDUM_CHANGED in content(main(stale))
    assert stale.context["form"]["text"].value() == TEXT
    assert stale.context["form"]["results"].value() == RESULTS
    assert "Result withdrawn" in content(main(stale))
    assert editor.encode() in stale.content and VALUES["narrative"].encode() not in stale.content
    assert "Marker history" in content(main(stale))
    fresh = additions.review(client, url)
    assert "Addendum marker results" not in content(main(fresh))
    assert ReportVersion.objects.count() == 1
    new = amendment(viewer_signer, case, first)
    assert editor.encode() not in client.get(url).content
    current = additions.linked_url(new, selected)
    assert editor.encode() in client.get(current).content
    record(signer, case, completion_id=selected.pk, narrative=REVISED, reason=REASON)
    signed = additions.confirm(client, current, claim(additions.review(client, current)))
    assert signed.status_code == 302
    assert editor.encode() not in client.get(current).content
    assert REVISED not in content(main(client.get(signed.url)))
    client.force_login(viewer_signer)
    shown = client.get(signed.url)
    assert REVISED in content(panel(shown, "Addendum marker results"))
    assert shared in content(panel(shown, "Marker results"))
    assert editor.encode() not in shown.content


def test_marker_controls_keep_only_visible_proposals_and_review_the_saved_list_revision(
    client, signer, viewer_signer, ready, choice, supervisor, synthetic_pdf
):
    case, slide = ready
    output = record(signer, case, slide_id=slide.pk, **VALUES).output
    target = sign(signer, case)
    client.force_login(signer)
    url = corrections.address(target)
    assert client.post(url, corrections.opening()).status_code == 302
    page = client.get(url)
    assert VALUES["narrative"] not in page.content.decode() and b"+0.00" not in page.content
    fields = page.context["form"].fields
    prefix = f"marker:{output}:"
    key, wording, number = (prefix + field for field in ("choice", "narrative", "intensity"))
    label = f"{choice.name} ({choice.code}, revision {choice.sequence})"
    assert list(fields[key].choices) == [("", "Leave unchanged"), (str(choice.pk), label)]
    assert isinstance(fields[key].widget, forms.Select)
    assert isinstance(fields[wording].widget, forms.Textarea)
    assert isinstance(fields[number].widget, forms.TextInput)
    assert fields[number].widget.input_type == "text"
    for name, field in fields.items():
        if name.startswith(prefix):
            assert not field.required and field.widget.attrs["autocomplete"] == "off"
            assert f"clear_{name}" in fields
    for changes, invalid in (
        ({key: str(choice.pk), f"clear_{key}": "on"}, key),
        ({f"clear_{wording}": "on"}, wording),
        ({f"clear_{number}": "on"}, prefix + "intensity_unit"),
        ({number: "1e-5"}, number),
        ({number: "-1.1234567"}, number),
        ({key: "not-a-choice"}, key),
    ):
        rejected = client.post(url, corrections.entries(target, **changes))
        assert rejected.context["form"].has_error(invalid)
        assert VALUES["narrative"] not in rejected.content.decode()
        assert "not-a-choice" not in rejected.content.decode()
    assert AmendmentRevision.objects.count() == 1
    changes = {key: str(choice.pk), f"clear_{wording}": "on", number: "-00.0100"}
    saved = corrections.entries(target, **changes)
    assert client.post(url, saved).status_code == 302
    setup.update_marker_choice(
        actor=supervisor,
        choice_id=choice.choice_id,
        expected_revision=1,
        is_active=False,
        reason=REASON,
    )
    older = client.post(url, saved)
    unsaved = dict(older.context["unsaved"])
    assert unsaved[fields[key].label] == label
    assert unsaved[fields[wording].label] == "Clear"
    assert unsaved[fields[number].label] == "-00.0100"
    unknown = client.post(url, saved | {key: "invalid-entry"})
    assert dict(unknown.context["unsaved"])[fields[key].label] == "Selection no longer available"
    assert "invalid-entry" not in unknown.content.decode()
    reviewed = corrections.review(client, target, **changes)
    assert reviewed.context["changes"] == [
        (fields[key].label, label),
        (fields[wording].label, ""),
        (fields[number].label, "-00.0100"),
    ]
    assert "Cleared" in content(panel(reviewed, "Review amendment"))
    assert VALUES["narrative"] not in reviewed.content.decode()
    assert "data-vr-kept" not in reviewed.content.decode()
    signed = corrections.confirm(client, target, corrections.evidence(reviewed))
    assert signed.status_code == 302
    assert label not in content(main(client.get(signed.url)))
    client.force_login(viewer_signer)
    assert label in content(panel(client.get(signed.url), "Marker results"))


def test_a_retired_unsaved_choice_cannot_move_to_a_different_output(
    client, ready, signer, histotechnologist, stain, choice, supervisor, synthetic_pdf
):
    case, slide = ready
    shared = record(signer, case, slide_id=slide.pk, **VALUES)
    original = sign(signer, case)
    selected = completed(signer, histotechnologist, case, original, stain)
    record(signer, case, completion_id=selected.pk, narrative="Separate finding.")
    added = issue(signer, case, original, selected.pk)
    client.force_login(signer)
    url = corrections.address(added)
    assert client.post(url, corrections.opening()).status_code == 302
    field = f"marker:{selected.output}:choice"
    second = f"marker:{shared.output}:choice"
    save = corrections.entries(original, target=added, **{field: str(choice.pk)})
    assert client.post(url, save).status_code == 302
    setup.update_marker_choice(
        actor=supervisor,
        choice_id=choice.choice_id,
        expected_revision=1,
        is_active=False,
        reason=REASON,
    )
    page = client.get(url)
    assert b"No active results" in page.content
    form = page.context["form"]
    assert len(form.fields[field].choices) == 2 and len(form.fields[second].choices) == 1
    assert "Separate finding." not in page.content.decode()
    rejected = client.post(url, save | {"revision": 2, second: str(choice.pk)})
    assert rejected.context["form"].errors[second] == [CHOICE_CHANGED]
    assert rejected.context["form"][field].value() == str(choice.pk)
    other = corrections.address(original)
    assert client.post(other, corrections.opening()).status_code == 302
    assert field not in client.get(other).context["form"].fields
    forged = client.post(other, corrections.entries(original, **{field: str(choice.pk)}))
    assert forged.context["form"].non_field_errors()
    assert AmendmentRevision.objects.count() == 3


@pytest.mark.confirmation
def test_unprintable_marker_refuses_signature_and_frozen_body_requires_confirmation(
    client, ready, signer, viewer_signer, histotechnologist, renderer
):
    case, slide = ready
    url = reverse("reports:sign", args=[case.pk])
    record(signer, case, slide_id=slide.pk, narrative="Synthetic \ue000 text.")
    client.force_login(histotechnologist)
    assert client.get(url).status_code == 403
    client.force_login(signer)
    review = client.get(url)
    assert b"data-vr-forget-content" in review.content
    refusal = client.post(
        url, {"seen": review.context["preview"].seen, "confirm_password": PASSWORD}
    )
    assert "cannot print a character in the marker result text" in content(main(refusal))
    assert not ReportVersion.objects.exists()
    record(signer, case, slide_id=slide.pk, narrative=REVISED, reason=REASON)
    issued = sign(signer, case)
    assert REVISED not in content(main(client.get(report(issued.number))))
    client.force_login(viewer_signer)
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    protected = client.get(report(issued.number))
    assert REVISED not in content(main(protected)) and protected.context["confirm_url"]
