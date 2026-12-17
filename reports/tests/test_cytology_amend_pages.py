"""Correct a printed adequacy through the signed source without changing the case."""

import pytest
from django.urls import reverse

from accounts.models import KeptDraft
from accounts.roles import PATIENT_CAPABILITY
from core.models import AccessRecord, AuditEvent, RevealConfirmationRule
from core.signoffs import intact, name_of
from cytology.models import PartRecord, Screening
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from jobs.models import Notice
from reports.amendment_fields import BAD_SELECTION, NO_CHANGES
from reports.models import AmendmentDraft, AmendmentRevision, ReportVersion
from reports.selectors import version_content, version_pdf
from reports.tests import test_addendum_staff as supplements
from reports.tests.addenda import addendum
from reports.tests.amendments import amendment
from reports.tests.conftest import IDENTIFIER_VALUE, PASSWORD, sign
from reports.tests.test_amendment_document import poppler
from reports.tests.test_amendment_staff import (
    NEW_NAME,
    address,
    confirm,
    entries,
    evidence,
    opening,
    reads,
    review,
)
from reports.tests.test_cytology_release import FIRST, NOTE, REVISED, SECOND
from reports.tests.test_cytology_release import ready as ready
from reports.tests.test_pages import html
from reports.tests.test_review_round1_storage import archive
from signout.tests.test_review_diagnosis_round1_interface import content, descendants, main, panel

pytestmark = pytest.mark.django_db

CORRECTION = {"adequacy:A": REVISED}
OTHER = {"site:B": "Revised example site."}
WHY = "Correct the assessment for part A."


@pytest.fixture
def first(signer, ready, identified, renderer):
    return sign(signer, ready)


def test_only_printed_parts_have_multiline_replacements_and_no_clear(client, first, signer, ready):
    client.force_login(signer)
    url = address(first)
    assert client.post(url, opening(reason=WHY)).url == url
    editor = client.get(url)
    draft = AmendmentDraft.objects.get()
    reads(editor, signer, ready, first, draft=draft)
    form = editor.context["form"]
    assert list(form.sections) == [
        "Diagnoses and comments",
        "Part sites",
        "Cytology adequacy",
        "Accession details",
    ]
    fields = {
        attrs["name"]: attrs
        for node in descendants(main(editor), "textarea")
        if (attrs := dict(node.attributes))["name"].startswith("adequacy:")
    }
    assert list(fields) == ["adequacy:A", "adequacy:B"]
    for key, attrs in fields.items():
        assert attrs["maxlength"] == "2000" and attrs["autocomplete"] == "off"
        assert "Leave out patient names" in form.fields[key].help_text
        assert f"clear_{key}" not in form.fields
        assert not form[key].value()
    assert "data-vr-forget-content" in dict(main(editor).attributes)
    for value in (NOTE, *FIRST.splitlines(), SECOND, IDENTIFIER_VALUE, "data-vr-kept"):
        assert value not in html(editor)
    for bad in ("preparations:A", "screening:A", "adequacy:C", "clear_adequacy:A"):
        refused = client.post(url, entries(first, reason=WHY, **OTHER, **{bad: "x"}))
        assert BAD_SELECTION in html(refused)
    for value in ("", " \r\n ", FIRST):
        refusal = client.post(url, entries(first, reason=WHY, **{"adequacy:A": value}))
        assert NO_CHANGES in html(refusal)
    long = client.post(url, entries(first, reason=WHY, **{"adequacy:A": "x" * 2001}))
    assert long.context["form"].has_error("adequacy:A", "max_length")
    assert draft.revisions.count() == 1
    changes = {**OTHER, "adequacy:A": REVISED.replace("\n", "\r\n")}
    missing = client.post(url, entries(first, reason="", **changes))
    assert missing.context["form"].has_error("reason", "required")
    assert missing.context["form"]["adequacy:A"].value() == changes["adequacy:A"]
    assert client.post(url, entries(first, reason=WHY, **changes)).url == url
    assert draft.revisions.get(revision=2).amendment_values == CORRECTION | OTHER
    stale = client.post(url, entries(first, reason=WHY, **{"adequacy:A": "Earlier tab."}))
    assert "Earlier tab." in content(panel(stale, "Your unsaved entries"))
    assert stale.context["form"]["adequacy:A"].value() == REVISED
    edited = review(client, first, reason=WHY, **OTHER)
    assert "Save your changes before reviewing" in html(edited)
    assert 'name="seen"' not in html(edited)
    assert draft.revisions.count() == 2 and not KeptDraft.objects.exists()


def test_renew_review_after_another_correction_and_keep_the_attribution_in_the_next_issue(
    client, first, ready, signer, viewer_signer, identified
):
    second = addendum(signer, ready, first)
    original_pdf = version_pdf(viewer_signer, first.number)
    original = version_content(viewer_signer, first.number)["cytology"]
    recorded = archive(PartRecord, Screening)
    client.force_login(signer)
    url = address(second)
    assert client.post(url, opening(reason=WHY)).url == url
    changes = CORRECTION | {"reason": WHY}
    assert client.post(url, entries(first, target=second, **changes)).url == url
    proposed = review(client, second, source=first, **changes)
    assert proposed.context["changes"] == [("Adequacy (A)", REVISED)]
    assert "Each corrected adequacy" in html(proposed)
    for value in (identified.family_name, SECOND, NOTE, IDENTIFIER_VALUE):
        assert value not in html(proposed)
    seen = evidence(proposed)
    third = amendment(viewer_signer, ready, first, values=list(OTHER.items()))
    stale = confirm(client, second, seen)
    assert "Source report changed" in html(stale)
    assert 'name="seen"' not in html(stale)
    assert ReportVersion.objects.count() == 3
    data = entries(third, target=second, revision=2, **changes)
    missing = client.post(url, data)
    assert missing.context["form"].has_error("reapply", "required")
    assert client.post(url, {**data, "reapply": "on"}).url == url
    fresh = review(client, second, source=third, revision=3, **changes)
    assert evidence(fresh) != seen
    released = confirm(client, second, evidence(fresh), revision=3)
    fourth = ReportVersion.objects.get(sequence=4)
    assert released.url == address(fourth, "version") and fourth.replaces_id == second.pk
    correction = version_content(viewer_signer, fourth.number)
    assert correction["amendment"]["reason"] == WHY
    assert correction["parts"][1]["site"] == OTHER["site:B"]
    assert correction["cytology"]["review"] == original["review"]
    a, b = correction["cytology"]["parts"]
    assert a["corrected_in"] == fourth.number and a["recorder"] == name_of(signer)
    assert a["adequacy"] == REVISED and b == original["parts"][1]
    assert a["preparations"] == original["parts"][0]["preparations"]

    client.force_login(viewer_signer)
    review_addition = supplements.preview(client, third.number)
    assert NOTE not in html(review_addition) and REVISED not in html(review_addition)
    issued = supplements.confirm(client, third.number, supplements.claim(review_addition))
    fifth = ReportVersion.objects.get(sequence=5)
    assert issued.url == address(fifth, "version")
    assert version_content(viewer_signer, fifth.number)["cytology"] == correction["cytology"]
    for issue in (fourth, fifth):
        text = content(panel(client.get(address(issue, "version")), "Cytology preparations"))
        printed = poppler(version_pdf(viewer_signer, issue.number)[1], "-layout").decode()
        for value in (
            *REVISED.splitlines(),
            "Corrected in",
            fourth.number,
            "Corrected by",
            "Corrected at",
            first.number,
        ):
            assert value in text and value in printed
        for private in (NOTE, "318.00700", FIRST.splitlines()[0]):
            assert private not in printed and private not in text
    assert version_pdf(viewer_signer, first.number) == original_pdf
    assert version_content(viewer_signer, first.number)["cytology"] == original
    assert all(intact(issue.signoff) for issue in ReportVersion.objects.select_related("signoff"))
    assert archive(*recorded) == recorded
    audits = AuditEvent.objects.filter(object_type__startswith="reports.").values()
    for value in (WHY, REVISED.splitlines()[0], NOTE, identified.family_name):
        assert value not in str((list(audits), list(Notice.objects.values())))


@pytest.mark.confirmation
def test_combined_identity_correction_still_needs_confirmation_and_the_grant(
    client, first, viewer_signer
):
    client.force_login(viewer_signer)
    url = address(first)
    assert client.post(url, opening(reason=WHY)).url == url
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    changes = CORRECTION | {"family_name": NEW_NAME, "reason": WHY}
    data = entries(first, **changes)
    refused = client.post(url, data, headers={"Referer": url})
    assert refused.url == reverse("account-confirm-reveal", query={"next": url})
    assert AmendmentRevision.objects.count() == 1
    assert (
        client.post(
            reverse("account-confirm-reveal"), {"next": url, "confirm_password": PASSWORD}
        ).url
        == url
    )
    assert client.post(url, data).url == url
    shown = review(client, first, **changes)
    assert NEW_NAME in html(shown) and REVISED.splitlines()[0] in html(shown)
    seen = evidence(shown)
    viewer_signer.user_permissions.remove(
        viewer_signer.user_permissions.get(codename=PATIENT_CAPABILITY)
    )
    for denied in (client.get(url), client.post(url, data), confirm(client, first, seen)):
        assert denied.status_code == 403
        assert NEW_NAME not in html(denied) and REVISED.splitlines()[0] not in html(denied)
        assert not AccessRecord.objects.filter(request_ref=denied["X-Request-ID"]).exists()
    assert ReportVersion.objects.count() == 1


def test_ordinary_amendments_offer_no_adequacy_control(client, signer, drafted, renderer):
    original = sign(signer, drafted)
    client.force_login(signer)
    url = address(original)
    assert client.post(url, opening()).url == url
    assert "Cytology adequacy" not in content(main(client.get(url)))
    assert BAD_SELECTION in html(client.post(url, entries(original, **CORRECTION)))
    assert AmendmentRevision.objects.count() == 1
