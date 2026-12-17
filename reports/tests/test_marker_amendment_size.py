"""A report can have more outputs than a single amendment form can submit."""

from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from django.conf import settings
from django.http import QueryDict
from django.urls import reverse

from accounts.roles import PATIENT_CAPABILITY
from cases.models import MAX_PARTS, designator_for
from core.models import RevealConfirmationRule
from histology.microtomy import Cut, cut_slides
from histology.tests.test_staining_services import done
from reports import amendment_fields, amendments, selectors
from reports.amendment_forms import OUTPUTS_PER_GROUP, AmendmentForm
from reports.models import AmendmentDraft, AmendmentRevision, ReportVersion
from reports.tests import test_amendment_staff as corrections
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import PASSWORD, sign
from reports.tests.test_marker_issuance import VALUES, record
from reports.tests.test_marker_issuance import stain as stain

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]


def submitted(form, step="save", **entries):
    """Post empty controls too, exactly as a browser does."""
    return {
        "step": step,
        **{
            field.name: field.value() or ""
            for field in form
            if field.widget_type != "checkbox" or field.value()
        },
        **entries,
    }


def test_largest_part_list_with_1167_outputs_stays_within_the_request_limit():
    letters = [designator_for(number) for number in range(1, MAX_PARTS + 1)]
    outputs = [f"S26-000001-A1-{n}" for n in range(1, 1168)]
    source = {
        "case": {},
        "patient": {"identifier": None},
        "parts": [{"designator": letter} for letter in letters],
        "diagnoses": [{"parts": [letter]} for letter in letters],
        "markers": [{"output": output, "choice": None, **VALUES} for output in outputs],
    }
    last = f"marker:{outputs[-1]}:proportion"
    editor = SimpleNamespace(
        fields=amendment_fields.fields(source, identity=True),
        draft_id=1,
        revision=2,
        source_id=1,
        source_changed=True,
        source_number="S26-000001-R2",
        category_changed=False,
        category_id=1,
        category_revision=1,
        reason="Correct the example site.",
        correct_call_log=True,
        values={last: "+00.000"},
    )
    options = {"categories": [("1:1", "Example")], "editor": editor}
    first = AmendmentForm(**options)
    # Count every Clear plus CSRF, the submitting button and the optional recovery checkbox.
    assert len(first.fields) + 3 < settings.DATA_UPLOAD_MAX_NUMBER_FIELDS
    assert len([key for key in first.fields if key.startswith("marker:")]) == 6 * OUTPUTS_PER_GROUP
    assert last not in first.fields and "site:ZZ" in first.fields
    post = submitted(first, reapply="on", **{"site:ZZ": "Revised site"})
    saved = AmendmentForm(QueryDict(urlencode(post)), group=first.marker_group, **options)
    assert saved.is_valid()
    assert saved.cleaned_data["values"] == [("site:ZZ", "Revised site"), (last, "+00.000")]
    final_group, label = list(first.fields["output_group"].choices)[-1]
    assert outputs[-1] in label and "saved changes" in label
    final = AmendmentForm(**options, group=final_group)
    assert final[last].value() == "+00.000"
    assert f"marker:{outputs[0]}:choice" not in final.fields


def test_conflicts_identify_only_the_edits_that_rely_on_changed_companion_values():
    output = "S26-000001-A1-1"
    source = {
        "case": {},
        "parts": [],
        "diagnoses": [],
        "patient": {"identifier": None},
        "markers": [
            {"output": output, "choice": None, **VALUES, "proportion": "", "proportion_unit": ""}
        ],
    }
    prefix = f"marker:{output}:"
    changes = {
        prefix + "narrative": "",
        prefix + "intensity": "",
        prefix + "proportion_unit": "Example",
    }
    fields = amendment_fields.fields(source, identity=False, saved=changes)
    assert {field.key for field in fields if field.marker_conflict} == set(changes)
    # Clearing the unit together with the value and adding a matching proportion resolve both.
    changes.update({prefix + "intensity_unit": "", prefix + "proportion": "+0.00"})
    fields = amendment_fields.fields(source, identity=False, saved=changes)
    assert [field.key for field in fields if field.marker_conflict] == [prefix + "narrative"]


def record_outputs(signer, bench, case, source, stain):
    slides = cut_slides(
        actor=bench,
        case_id=case.pk,
        cuts=[Cut(source.block_id, source.block.slides.count() + 1, OUTPUTS_PER_GROUP + 2)],
        kind="initial",
        stain=stain.pk,
    )
    done(bench, case, *slides)
    return sorted(record(signer, case, slide_id=slide.pk, **VALUES).output for slide in slides)


@pytest.fixture
def issued(slide_case, signer, histotechnologist, stain):
    case, source = slide_case
    outputs = record_outputs(signer, histotechnologist, case, source, stain)
    return case, sign(signer, case), outputs


def test_groups_keep_exact_edits_and_clears_and_review_the_whole_revision(
    client, issued, signer, viewer_signer
):
    _, target, outputs = issued
    first, last = outputs[0], outputs[-1]
    intensity = f"marker:{first}:intensity"
    unit = f"marker:{first}:intensity_unit"
    other = f"marker:{last}:proportion"
    url = corrections.address(target)
    client.force_login(signer)
    assert client.post(url, corrections.opening()).status_code == 302
    form = client.get(url).context["form"]
    assert other not in form.fields and "leave_conflicts" not in form.fields
    assert VALUES["narrative"] not in str(form)
    edits = {"site:A": "Revised site", f"clear_{intensity}": "on", f"clear_{unit}": "on"}
    refused = client.post(url, submitted(form, "outputs", output_group="2", **edits))
    assert refused.context["form"].has_error("output_group")
    assert refused.context["form"][f"clear_{unit}"].value()
    assert refused.context["form"]["site:A"].value() == edits["site:A"]
    assert client.post(url, submitted(form, **edits)).status_code == 302
    saved = client.get(url).context["form"]
    assert saved[f"clear_{intensity}"].value()
    stale = submitted(saved, "outputs", output_group="2", **{"site:A": "Earlier tab"})
    switched = client.post(url, submitted(saved, "outputs", output_group="2"))
    second = switched.context["form"]
    assert second["site:A"].value() == edits["site:A"]
    assert intensity not in second.fields and other in second.fields
    assert b"data-vr-kept" not in switched.content and b"family_name" not in switched.content
    assert AmendmentRevision.objects.count() == 2
    forged = client.post(url, submitted(second, **{intensity: "+1.00"}))
    assert amendment_fields.BAD_SELECTION in forged.context["form"].non_field_errors()
    incomplete = submitted(saved, **{"site:A": "Must not remove an omitted edit"})
    del incomplete[intensity]
    assert client.post(url, incomplete).context["form"].has_error(intensity)
    bad_group = submitted(saved, "outputs", output_group="999")
    assert client.post(url, bad_group).context["form"].has_error("output_group")
    assert AmendmentRevision.objects.count() == 2
    assert client.post(url, submitted(second, **{other: "-00.0100"})).status_code == 302
    head = AmendmentRevision.objects.get(revision=3)
    assert head.amendment_values == {
        "site:A": edits["site:A"],
        intensity: "",
        unit: "",
        other: "-00.0100",
    }
    for step in ("outputs", "save"):
        rejected = client.post(url, stale | {"step": step})
        assert b"Your unsaved entries" in rejected.content
        assert dict(rejected.context["unsaved"])["Site (A)"] == "Earlier tab"
        assert rejected.context["form"]["site:A"].value() == edits["site:A"]
        assert rejected.context["editor"].values == head.amendment_values
    assert AmendmentRevision.objects.count() == 3
    current = client.get(url).context["form"]
    dirty = client.post(url, submitted(current, "preview", clinical_history="Unsaved."))
    assert b"Save your changes before reviewing" in dirty.content
    review = client.post(url, submitted(current, "preview"))
    assert review.context["changes"] == [
        ("Site (A)", "Revised site"),
        (f"Marker intensity ({first})", ""),
        (f"Marker intensity unit ({first})", ""),
        (f"Marker proportion ({last})", "-00.0100"),
    ]
    signed = corrections.confirm(client, target, corrections.evidence(review), revision=3)
    assert signed.status_code == 302
    issue = ReportVersion.objects.get(replaces_id=target.pk)
    markers = selectors.version_content(viewer_signer, issue.number)["markers"]
    assert markers[0]["intensity"] == markers[0]["intensity_unit"] == ""
    assert markers[-1]["proportion"] == "-00.0100"
    assert markers[-1]["corrected_in"] == markers[0]["corrected_in"] == issue.number
    assert all("corrected_in" not in marker for marker in markers[1:-1])


@pytest.mark.confirmation
def test_group_switch_preserves_visible_non_marker_edits_only_after_confirmation(
    client, issued, viewer_signer, monkeypatch
):
    case, target, outputs = issued
    url = corrections.address(target)
    client.force_login(viewer_signer)
    assert client.post(url, corrections.opening()).status_code == 302
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    form = client.get(url).context["form"]
    post = submitted(
        form,
        "outputs",
        output_group="2",
        family_name=corrections.NEW_NAME,
        correct_call_log="on",
        clear_clinical_history="on",
        **{"site:A": "Unsaved site"},
    )
    refused = client.post(url, post, headers={"Referer": url})
    assert refused.url == reverse("account-confirm-reveal", query={"next": url})
    client.post(reverse("account-confirm-reveal"), {"next": url, "confirm_password": PASSWORD})
    switched = client.post(url, post)
    draft = AmendmentDraft.objects.get()
    corrections.reads(switched, viewer_signer, case, target, draft=draft, reveal=True)
    shown = switched.context["form"]
    assert shown["family_name"].value() == corrections.NEW_NAME
    assert shown["site:A"].value() == "Unsaved site"
    assert shown["clear_clinical_history"].value() and shown["correct_call_log"].value()
    assert f"marker:{outputs[-1]}:narrative" in shown.fields
    assert all(field.value() != corrections.NEW_NAME for field in shown.hidden_fields())
    assert draft.revisions.count() == 1
    read = amendments.amendment_editor

    def revoke_after_read(*args, **kwargs):
        editor = read(*args, **kwargs)
        viewer_signer.user_permissions.remove(
            viewer_signer.user_permissions.get(codename=PATIENT_CAPABILITY)
        )
        return editor

    monkeypatch.setattr(amendments, "amendment_editor", revoke_after_read)
    denied = client.post(url, submitted(shown, "outputs", output_group="1"))
    assert denied.status_code == 403
    assert corrections.NEW_NAME not in denied.content.decode()


@pytest.mark.parametrize("conflicts", ["current", "other", "both"])
def test_conflicting_units_after_replacement_require_explicit_recovery_across_groups(
    client, issued, signer, viewer_signer, conflicts
):
    case, original, outputs = issued
    target = addendum(signer, case, original)
    first, last = (f"marker:{output}:intensity" for output in (outputs[0], outputs[-1]))
    valid = f"marker:{outputs[-2]}:narrative"
    same_output = f"marker:{outputs[-1]}:proportion"
    previous = {
        f"{first}_unit": "Example A",
        f"{last}_unit": "Example B",
        valid: "Keep this.",
        same_output: "-00.010",
    }
    head = saved(signer, case, target, values=list(previous.items()))
    # Remove the signed value that gave meaning to each affected proposed unit.
    remove = []
    if conflicts != "other":
        remove.extend([first, f"{first}_unit"])
    if conflicts != "current":
        remove.extend([last, f"{last}_unit"])
    amendment(
        viewer_signer,
        case,
        original,
        values=[(key, "") for key in remove],
    )
    client.force_login(signer)
    url = corrections.address(target)
    form = client.get(url).context["form"]
    assert form.editor.source_changed
    edit = (
        {f"marker:{outputs[0]}:narrative": "New wording for the first group."}
        if conflicts == "other"
        else {first: "+0.00"}
    )
    recovery = submitted(form, reapply="on", leave_conflicts="on", **edit)
    if conflicts == "current":
        assert "leave_conflicts" not in form.fields
        assert (
            amendment_fields.BAD_SELECTION
            in client.post(url, recovery).context["form"].non_field_errors()
        )
        assert head.draft.revisions.count() == 2
        return
    blocked = client.post(url, submitted(form, reapply="on", **edit))
    assert "group 2" in str(blocked.context["form"].errors["output_group"])
    for key, value in edit.items():
        assert blocked.context["form"][key].value() == value
    refused = client.post(url, submitted(form, "outputs", output_group="2", **edit))
    assert refused.context["form"].has_error("output_group")
    assert not form["leave_conflicts"].value()
    assert set(form.conflicts) == {f"{last}_unit"}
    second = client.post(url, submitted(form, "outputs", output_group="2")).context["form"]
    assert second.marker_group == "2" and not second["reapply"].value()
    if conflicts == "both":
        blocked = client.post(url, submitted(second, reapply="on", **{last: "+0.00"}))
        assert "group 1" in str(blocked.context["form"].errors["output_group"])
    else:
        assert "leave_conflicts" not in second.fields
    for step in ("outputs", "preview"):
        rejected = client.post(url, submitted(form, step, leave_conflicts="on", reapply="on"))
        assert rejected.context["form"].has_error("leave_conflicts")
    unconfirmed = client.post(url, recovery | {"reapply": ""})
    assert unconfirmed.context["form"].has_error("reapply")
    assert head.draft.revisions.count() == 2
    assert client.post(url, recovery).status_code == 302
    assert head.draft.revisions.get(revision=2).amendment_values == previous
    kept = previous | edit
    del kept[f"{last}_unit"]
    assert head.draft.revisions.get(revision=3).amendment_values == kept
    resumed = client.get(url).context["form"]
    assert "leave_conflicts" not in resumed.fields
    assert client.post(url, submitted(resumed, "preview")).context["preview"].values == kept
