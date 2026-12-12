"""Holding, signing with rejected material, and what reaches the frozen report and PDF."""

import json

import pytest
from django.core.exceptions import ValidationError

from reports import render, seen
from reports.models import ReportFile, ReportVersion
from reports.rules import HELD, NOT_COVERED
from reports.selectors import preview_content
from reports.tests.conftest import nothing_signed, sign
from reports.tests.test_pages import html, post, seen_on, sign_url
from reports.tests.test_printable_characters import read_text
from reports.tests.test_render import content
from reports.views import CHANGES
from requisitions.models import Decision
from signout.diagnosis import save_diagnosis
from signout.services import assign_case

from .helpers import contact, decided, gross, raised

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]

HEADING = "Specimen condition and disposition"


def test_signer_sees_a_raise_resolve_cycle_even_with_an_unchanged_report(
    client, drafted, signer, accessioner, reason, parts
):
    client.force_login(signer)
    before = seen_on(client.get(sign_url(drafted)))
    first = raised(accessioner, drafted, reason, parts[0])
    second = raised(accessioner, drafted, reason)
    decided(accessioner, first)
    assert HELD in preview_content(signer, drafted.pk).blockers
    assert HELD in html(client.get(sign_url(drafted)))
    with pytest.raises(ValidationError, match="requisition holds"):
        sign(signer, drafted, seen=before)
    decided(accessioner, second)
    current = preview_content(signer, drafted.pk)
    assert not current.blockers
    assert seen.read(before).differences(seen.read(current.seen)) == ["issues"]
    response = post(client, drafted, seen=before)
    assert response.status_code == 200 and CHANGES["issues"] in html(response)
    assert seen_on(response) == current.seen
    assert nothing_signed()
    assert post(client, drafted, seen=current.seen).status_code == 302


def test_rejection_replaces_neither_diagnosis_nor_gross_record_and_prints_failed_parts(
    client, case, parts, accessioner, supervisor, assistant, signer, participant, reason, lab
):
    first, second = parts
    review = raised(accessioner, case, reason, specimen_failure=True)
    decided(accessioner, review, condition="At receipt", disposition="Reviewed on arrival")
    issue = raised(accessioner, case, reason, first)
    decided(
        accessioner,
        issue,
        "reject",
        condition="Seal broken\nNo material received",
        disposition="Returned to sender",
    )
    missing = raised(accessioner, case, reason, second, specimen_failure=True)
    confirmation = contact(accessioner, missing, participant, result="confirmed", occurred_at=None)
    assert missing.raised_at <= confirmation.occurred_at <= confirmation.recorded_at
    long_lines = "Line of synthetic text.\n" * 72
    condition = "Label <unclear>\n" + long_lines + "End of condition"
    disposition = "Confirmed by client\n" + "x" * 1600 + "\nEnd of disposition"
    decided(
        accessioner,
        missing,
        "relabel",
        confirmation_id=confirmation.pk,
        condition=condition,
        disposition=disposition,
    )
    gross(assistant, second)
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
    assert preview_content(signer, case.pk).blockers == (NOT_COVERED.format(parts="B"),)
    with pytest.raises(ValidationError, match="part B"):
        sign(signer, case)
    save_diagnosis(actor=signer, case_id=case.pk, parts=[second.pk], text="Synthetic finding")
    preview = preview_content(signer, case.pk)
    assert not preview.blockers
    client.force_login(signer)
    page = client.get(sign_url(case)).content.decode()
    assert HEADING in page and "Label &lt;unclear&gt;<br>" in page
    assert "<unclear>" not in page and "Returned to sender" in page
    sign(signer, case, seen=preview.seen)
    version = ReportVersion.objects.with_content().get()
    frozen = json.loads(version.content)
    assert frozen["parts"] == preview.content["parts"]
    left, right = frozen["parts"]
    assert left["rejected"] and not left["gross"]
    assert right["gross"] and "rejected" not in right
    assert [row["outcome"] for row in left["dispositions"]] == ["Accepted", "Rejected"]
    assert [row["outcome"] for row in right["dispositions"]] == ["Accepted", "Relabelled"]
    assert right["dispositions"][-1]["condition"] == condition
    assert right["dispositions"][-1]["disposition"] == disposition
    assert [row["parts"] for row in frozen["diagnoses"]] == [["B"]]
    text = read_text(bytes(ReportFile.objects.with_pdf().get().pdf))
    assert HEADING in text and "Seal broken\nNo material received" in text
    assert "Returned to sender" in text and "Relabelled" in text and "Rejected" in text
    assert text.count("At receipt") == 2 and "Label <unclear>" in text
    assert text.count("Line of synthetic text.") == 72
    assert "End of condition" in text and "End of disposition" in text
    assert text.count("x" * 20) >= 60
    gross_section = text.split("Gross description")[1].split(HEADING)[0]
    assert "B. Skin, right shoulder" in gross_section
    assert "A. Skin" not in gross_section and "Not recorded" not in gross_section
    for private in (
        reason.code,
        reason.name,
        participant.name,
        "Internal intake",
        "Internal decision",
    ):
        assert private not in version.content and private not in text and private not in page


def test_rejection_after_grossing_keeps_the_record_in_the_report(
    assigned, parts, signer, accessioner, reason
):
    issue = raised(accessioner, assigned, reason, parts[0])
    decided(accessioner, issue, "reject", reviewed_material=True)
    save_diagnosis(actor=signer, case_id=assigned.pk, parts=[parts[1].pk], text="Synthetic finding")
    sign(signer, assigned)
    text = read_text(bytes(ReportFile.objects.with_pdf().get().pdf))
    assert "A. Skin, left forearm" in text.split("Gross description")[1].split(HEADING)[0]
    assert "Rejected" in text.split(HEADING)[1]


def test_immutable_report_wording_must_be_printable_before_decision(case, accessioner, reason):
    issue = raised(accessioner, case, reason, specimen_failure=True)
    for field in ("condition", "disposition"):
        with pytest.raises(ValidationError) as refusal:
            decided(accessioner, issue, **{field: "Unprintable\u2603"})
        assert list(refusal.value.message_dict) == [field]
        assert "Unprintable" not in str(refusal.value)
    assert not Decision.objects.exists()
    # Frozen spelling is preserved. The report will compose the accent before printing.
    accepted = decided(accessioner, issue, condition="E\u0301tiquette")
    assert accepted.condition == "E\u0301tiquette"


def test_report_without_intake_fields_has_its_original_sections():
    frozen = content(diagnoses=2)
    doc = render.presentation(frozen)
    assert doc["parts"] == doc["gross_parts"] and not doc["affected_parts"]
    assert HEADING not in render.render_html(frozen)
    text = read_text(render.render_pdf(frozen))
    assert HEADING not in text
    assert "Received in formalin, piece 1." in text and "Received in formalin, piece 2." in text
