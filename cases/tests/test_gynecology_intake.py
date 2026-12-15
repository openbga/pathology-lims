"""Accession-time gynecologic history, its route checks, and transaction boundaries."""

from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.kept import keepable
from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from cases.models import Case, Part
from cases.services import PartError, accession_receipt
from cases.tests.test_pages import data  # noqa: F401 - complete synthetic accession POST
from catalog.models import CaseKind, CaseType
from core.models import AuditEvent
from cytology import gynecology
from cytology.models import GynecologyHistory, GynecologyWorkflow, Workflow
from cytology.tests.test_gynecology_pages import current_data
from patients.models import Patient
from requisitions.models import Deficiency, DeficiencyReason


@pytest.fixture
def gyn(db):
    return CaseType.objects.create(
        code="GYN-EXAMPLE",
        name="Example gynecologic cytology",
        kind=CaseKind.GYN_CYTOLOGY,
        prefix="G",
    )


def test_receipt_records_one_history_for_parts_in_order_and_retries(
    accessioner, accession_args, gyn
):
    args = accession_args(case_type=gyn, submission_id=uuid4())
    args["parts"].append({**args["parts"][0], "site_text": "Second synthetic source"})
    args["gynecology"] = {
        "last_menstrual_period": "Early last month, as reported",
        "biopsy": "Earlier biopsy reported",
        "adjunct_tests": "Example adjunct requested",
        "other_history": [{"label": "Other context", "value": ""}],
        "preparations": ["smear", "liquid_based"],
    }
    receipt, created = accession_receipt(actor=accessioner, **args)
    assert created is True
    assert receipt.number.startswith("G")
    assert GynecologyWorkflow.objects.filter(case_id=receipt.pk).exists()
    assert not Workflow.objects.filter(case_id=receipt.pk).exists()
    parts = list(Part.objects.filter(case_id=receipt.pk).order_by("sequence"))
    assert [part.designator for part in parts] == ["A", "B"]
    entry = GynecologyHistory.objects.get()
    assert entry.patient_id == args["patient"].pk
    assert entry.recorded_by_id == accessioner.pk
    assert entry.preparations == {str(parts[0].pk): "smear", str(parts[1].pk): "liquid_based"}
    assert entry.last_menstrual_period == args["gynecology"]["last_menstrual_period"]
    assert entry.prior_abnormal_reports == entry.treatment == ""
    assert entry.other_history == args["gynecology"]["other_history"]
    event = AuditEvent.objects.get(action="cytology.gynecology_recorded")
    assert {"patient", "patient_id"}.isdisjoint(event.after)
    assert event.after["biopsy"] == args["gynecology"]["biopsy"]
    assert accession_receipt(actor=accessioner, **{**args, "gynecology": {"preparations": []}}) == (
        receipt,
        False,
    )
    assert GynecologyHistory.objects.count() == 1
    assert AuditEvent.objects.filter(action="cytology.gynecology_recorded").count() == 1


def test_bare_gynecologic_receipt_does_not_query_history(accessioner, accession_args, gyn):
    with CaptureQueriesContext(connection) as queries:
        receipt, _ = accession_receipt(actor=accessioner, **accession_args(case_type=gyn))
    assert not any("cytology_gynecologyhistory" in query["sql"] for query in queries)
    assert GynecologyWorkflow.objects.filter(case_id=receipt.pk).exists()
    assert not GynecologyHistory.objects.exists()


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {},
        {"preparations": "smear"},
        {"preparations": ["smear", "liquid_based"]},
        {"preparations": ["smear"], "patient": 1},
        {"preparations": ["smear"], "last_menstrual_period": 17},
        {"preparations": ["smear"], "other_history": [{"label": "", "value": "Example"}]},
    ],
)
def test_invalid_history_leaves_no_case(accessioner, accession_args, gyn, payload):
    with pytest.raises(ValidationError):
        accession_receipt(actor=accessioner, **accession_args(case_type=gyn, gynecology=payload))
    assert not Case.objects.exists()
    assert not GynecologyHistory.objects.exists()


def test_bad_preparation_identifies_its_part(accessioner, accession_args, gyn):
    args = accession_args(case_type=gyn, gynecology={"preparations": ["smear", []]})
    args["parts"] *= 2
    with pytest.raises(PartError) as error:
        accession_receipt(actor=accessioner, **args)
    assert error.value.index == 1
    assert "preparation" in error.value.message_dict
    assert not Case.objects.exists()


def test_route_and_access_rechecked(accessioner, accession_args, gyn, nongyn, billing):
    answers = {"preparations": ["smear"]}
    with pytest.raises(PermissionDenied):
        accession_receipt(actor=billing, **accession_args(case_type=gyn, gynecology=answers))
    with pytest.raises(ValidationError, match="require a gynecologic case type"):
        accession_receipt(actor=accessioner, **accession_args(case_type=nongyn, gynecology=answers))
    CaseType.objects.filter(pk=gyn.pk).update(kind=CaseKind.SURGICAL)
    with pytest.raises(ValidationError, match="case type changed"):
        accession_receipt(
            actor=accessioner,
            **accession_args(case_type=gyn, expected_gynecologic=True, gynecology=answers),
        )
    assert not Case.objects.exists()
    receipt, _ = accession_receipt(actor=accessioner, **accession_args(case_type=nongyn))
    assert Workflow.objects.filter(case_id=receipt.pk).exists()
    assert not GynecologyWorkflow.objects.exists()


def test_a_history_refusal_rolls_back_patient_number_parts_and_files(
    accessioner, accession_args, female, gyn, monkeypatch
):
    initial_patients = Patient.objects.count()
    initial_events = AuditEvent.objects.count()
    args = accession_args(
        case_type=gyn,
        patient=None,
        new_patient={"family_name": "Synthetic intake", "sex": female},
        files=[inspect_bytes("example.txt", b"Synthetic requisition")],
        gynecology={"preparations": ["smear"]},
    )
    with monkeypatch.context() as patch:
        patch.setattr(gynecology, "history_for_case", lambda *_args: None)
        with pytest.raises(ValidationError, match="history is unavailable"):
            accession_receipt(actor=accessioner, **args)
    assert Patient.objects.count() == initial_patients
    assert AuditEvent.objects.count() == initial_events
    assert not Part.objects.exists()
    assert not Attachment.objects.exists()
    assert not GynecologyWorkflow.objects.exists()
    assert not Case.objects.exists()
    receipt, _ = accession_receipt(actor=accessioner, **args)
    assert receipt.sequence == 1
    assert Attachment.objects.count() == 1


def test_accession_form_redraws_history_and_requires_each_active_preparation(
    client,
    accessioner,
    billing,
    clinic,
    patient,
    gyn,
    data,  # noqa: F811
):
    url = reverse("cases:new", query={"client": clinic.pk})
    client.force_login(billing)
    assert client.get(url).status_code == 403
    assert client.post(url, data).status_code == 403

    client.force_login(accessioner)
    page = client.get(url)
    assert not page.context["show_gynecology"]
    posted = {
        **data,
        "case_type": gyn.pk,
        "gynecology_types_shown": page.context["form"]["gynecology_types_shown"].value(),
        "last_menstrual_period": "Around the start of the last month",
        "adjunct_tests": "Synthetic adjunct request",
        "other-history-TOTAL_FORMS": "1",
        "other-history-INITIAL_FORMS": "0",
        "other-history-0-label": "Requisition context",
        "other-history-0-value": "Example context as written",
    }
    shown = client.post(url, {**posted, "show_case_type_fields": "1"})
    assert shown.context["show_gynecology"]
    assert b"Leave unanswered fields blank" in shown.content
    found = client.post(url, {**posted, "find_patient": "1"})
    assert b"Example context as written" in found.content
    assert "no-store" in found.headers["Cache-Control"]
    assert b"data-vr-kept-fields" not in found.content
    assert patient.family_name.encode() not in found.content
    assert "last_menstrual_period" not in keepable(found.context["form"])[0]
    assert not keepable(found.context["other_history"].forms[0])[0]

    added = client.post(url, {**posted, "add_history": "1"})
    assert len(added.context["other_history"].forms) == 2
    assert added.context["other_history"].forms[1].fields["label"].widget.attrs["autofocus"]
    assert b"Example context as written" in added.content
    added_part = client.post(url, {**posted, "add_part": "1"})
    assert b"Part B" in added_part.content
    assert b"Example context as written" in added_part.content

    invalid = client.post(
        url,
        {
            **posted,
            "files": SimpleUploadedFile("example.txt", b"Synthetic requisition"),
            "other-history-0-label": "",
        },
    )
    assert invalid.context["formset"].forms[0].errors["preparation"]
    assert invalid.context["other_history"].forms[0].errors["label"]
    assert b"Example context as written" in invalid.content
    assert b"Choose your files again before saving." in invalid.content
    assert not Case.objects.exists()
    assert not Attachment.objects.exists()

    reason = DeficiencyReason.objects.create(code="IDENTIFY", name="Example missing information")
    posted.update(
        {
            "part-TOTAL_FORMS": "2",
            "part-0-preparation": "liquid_based",
            "part-1-containers": "1",  # An unused extra part does not need a preparation.
            "deficiency_reason": f"{reason.pk}:{reason.revision}",
            "deficiency_part": "1",
            "deficiency_kind": "failure",
            "deficiency_note": "Example deficiency note",
        }
    )
    saved = client.post(url, posted)
    assert saved.status_code == 302
    assert client.post(url, posted).url == saved.url
    recorded = GynecologyHistory.objects.get()
    assert recorded.treatment == ""
    assert Deficiency.objects.get().part_id == Part.objects.get().pk
    assert recorded.preparations == {str(Part.objects.get().pk): "liquid_based"}
    listed = client.get(reverse("cases:list"))
    assert b"Synthetic adjunct request" not in listed.content
    assert b"Example context as written" not in listed.content


def test_accession_summarizes_an_invalid_history_row_by_itself(
    client,
    accessioner,
    clinic,
    gyn,
    data,  # noqa: F811
):
    client.force_login(accessioner)
    url = reverse("cases:new", query={"client": clinic.pk})
    posted = {
        **data,
        "case_type": gyn.pk,
        "part-0-preparation": "liquid_based",
        "biopsy": "Example biopsy answer",
        "other-history-TOTAL_FORMS": "1",
        "other-history-INITIAL_FORMS": "0",
        "other-history-0-label": "",
        "other-history-0-value": "Synthetic answer without a label",
    }

    invalid = client.post(url, posted)

    assert invalid.status_code == 200
    assert invalid.context["formset"].is_valid()
    assert not invalid.context["form"].errors.as_data().keys() - {"__all__"}
    assert b"Check the history fields below." in invalid.content
    assert b'role="alert"' in invalid.content
    row = invalid.context["other_history"].forms[0]
    assert row.errors["label"] == ["Give the history field a label."]
    assert row.fields["label"].widget.attrs["autofocus"]
    assert row["value"].value() == posted["other-history-0-value"]
    assert invalid.context["form"]["biopsy"].value() == posted["biopsy"]
    assert invalid.context["formset"].forms[0]["preparation"].value() == "liquid_based"
    assert not Case.objects.exists()


def test_accession_can_omit_a_selected_history_row_at_capacity(
    client,
    accessioner,
    clinic,
    gyn,
    data,  # noqa: F811
):
    client.force_login(accessioner)
    url = reverse("cases:new", query={"client": clinic.pk})
    posted = {
        **data,
        "case_type": gyn.pk,
        "part-0-preparation": "liquid_based",
        "other-history-TOTAL_FORMS": "50",
        "other-history-INITIAL_FORMS": "0",
        **{f"other-history-{index}-label": f"Example field {index}" for index in range(50)},
        **{f"other-history-{index}-value": f"Example answer {index}" for index in range(50)},
        "other-history-49-label": "",
        "other-history-49-DELETE": "on",
    }
    assert client.post(url, posted).status_code == 302
    entry = GynecologyHistory.objects.get()
    assert entry.other_history == [
        {"label": f"Example field {index}", "value": f"Example answer {index}"}
        for index in range(49)
    ]


def test_accession_and_correction_count_stored_line_endings(
    client,
    accessioner,
    clinic,
    gyn,
    data,  # noqa: F811
):
    client.force_login(accessioner)
    accession_url = reverse("cases:new", query={"client": clinic.pk})
    answer = "a" * 1998 + "\r\nb"
    over_limit = {
        "adjunct_tests": answer + "c",
        "other-history-0-value": answer + "c",
    }
    intake = data | {
        "case_type": gyn.pk,
        "part-0-preparation": "smear",
        "other-history-TOTAL_FORMS": "1",
        "other-history-INITIAL_FORMS": "0",
        "other-history-0-label": "Example field",
    }
    denied_intake = client.post(accession_url, intake | over_limit)
    intake_form = denied_intake.context["form"]
    intake_row = denied_intake.context["other_history"].forms[0]
    assert intake_form.has_error("adjunct_tests", "max_length")
    assert intake_row.has_error("value", "max_length")
    assert intake_form["adjunct_tests"].value() == intake_row["value"].value() == answer + "c"
    assert not Case.objects.exists()

    at_limit = {"adjunct_tests": answer, "other-history-0-value": answer}
    assert client.post(accession_url, intake | at_limit).status_code == 302
    entry = GynecologyHistory.objects.get()
    stored_answer = answer.replace("\r\n", "\n")
    assert entry.adjunct_tests == entry.other_history[0]["value"] == stored_answer

    correction_url = reverse("cytology:gynecology-history", args=[entry.case_id])
    correction = current_data(client.get(correction_url)) | {"reason": "Requisition reviewed."}
    denied_correction = client.post(correction_url, correction | over_limit)
    correction_form = denied_correction.context["form"]
    correction_row = denied_correction.context["other_history"].forms[0]
    assert correction_form.errors["adjunct_tests"] == intake_form.errors["adjunct_tests"]
    assert correction_row.errors["value"] == intake_row.errors["value"]
    assert GynecologyHistory.objects.count() == 1

    corrected = correction | at_limit | {"prior_abnormal_reports": "No"}
    assert client.post(correction_url, corrected).status_code == 302
    latest = GynecologyHistory.objects.get(previous=entry)
    assert latest.prior_abnormal_reports == "No"
    assert latest.adjunct_tests == latest.other_history[0]["value"] == stored_answer


def test_case_type_switches_refuse_mixed_and_stale_input(
    client,
    accessioner,
    clinic,
    gyn,
    data,  # noqa: F811
):
    client.force_login(accessioner)
    url = reverse("cases:new", query={"client": clinic.pk})
    opened = client.get(url)
    evidence = opened.context["form"]["gynecology_types_shown"].value()
    mixed = client.post(
        url,
        {
            **data,
            "gynecology_types_shown": evidence,
            "last_menstrual_period": "Answer retained",
            "part-0-preparation": "smear",
        },
    )
    assert mixed.context["show_gynecology"]
    assert b"require a gynecologic case type" in mixed.content
    assert b"Answer retained" in mixed.content
    assert not Case.objects.exists()

    CaseType.objects.filter(pk=gyn.pk).update(kind=CaseKind.SURGICAL)
    stale = client.post(url, {**data, "case_type": gyn.pk, "gynecology_types_shown": evidence})
    assert b"The case type changed." in stale.content
    assert not Case.objects.exists()
    refreshed = stale.context["form"]["gynecology_types_shown"].value()
    saved = client.post(url, {**data, "case_type": gyn.pk, "gynecology_types_shown": refreshed})
    assert saved.status_code == 302
    assert not GynecologyHistory.objects.exists()
