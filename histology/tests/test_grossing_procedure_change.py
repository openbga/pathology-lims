"""A grossing editor must review a new procedure before saving its preserved entries."""

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse

from cases.tests.issued import correct_part
from core.models import AuditEvent
from histology.models import Block, Grossing
from histology.services import correct_grossing, gross_part
from histology.tests.test_pages import gross_post
from patients.tests.test_database import Worker, waiting
from snippets.models import Scope, Target
from snippets.services import create_snippet

pytestmark = pytest.mark.django_db
CHANGED = "The procedure for this part changed while this form was open."
TYPED = "''An example note kept verbatim.\nSecond line.''"


def change_procedure(actor, part, procedure):
    correct_part(
        actor=actor,
        case_id=part.case_id,
        part_id=part.pk,
        procedure=procedure.pk,
        reason="Corrected the procedure on the example part.",
    )


@pytest.mark.parametrize("action", ["gross", "correct"])
def test_procedure_redraw_preserves_entries_and_refreshes_snippets(
    client, assistant, supervisor, case, parts, grossed, excision, action
):
    part = parts[1] if action == "gross" else parts[0]
    for procedure_id, text in (
        (part.procedure_id, "First example wording."),
        (excision.pk, "Second example wording."),
    ):
        create_snippet(
            supervisor,
            scope=Scope.SHARED,
            target=Target.GROSS,
            code="REVIEW",
            procedure_id=procedure_id,
            text=text,
        )

    client.force_login(assistant)
    url = reverse(f"histology:{action}", args=[case.pk, part.pk])
    opened = client.get(url)
    form = opened.context["form"]
    assert form["expected_procedure_id"].value() == part.procedure_id
    assert opened.context["gross_snippets"]["REVIEW"] == "First example wording."
    data = gross_post(part, "Example block", description=TYPED, inking="Example inking")
    if action == "correct":
        data.update(expected_revision=form["expected_revision"].value(), reason="Example reason.")
    change_procedure(supervisor, part, excision)

    before = (Grossing.objects.count(), Block.objects.count(), AuditEvent.objects.count())
    refused = client.post(url, data)
    assert refused.status_code == 200
    assert CHANGED.encode() in refused.content
    assert b"Review the current procedure and gross description" in refused.content
    assert refused.context["part"].procedure == excision.name
    assert refused.context["gross_snippets"]["REVIEW"] == "Second example wording."
    form = refused.context["form"]
    assert len(form.non_field_errors()) == 1
    assert form["expected_procedure_id"].value() == str(excision.pk)
    assert form["description"].value() == TYPED
    assert form["inking"].value() == "Example inking"
    if action == "correct":
        assert form["reason"].value() == "Example reason."
        grossed.refresh_from_db()
        assert grossed.revision == 1
    else:
        assert refused.context["formset"].forms[0]["content_note"].value() == "Example block"
    assert (Grossing.objects.count(), Block.objects.count(), AuditEvent.objects.count()) == before
    assert client.post(url, data).status_code == 200

    data["expected_procedure_id"] = form["expected_procedure_id"].value()
    assert client.post(url, data).status_code == 302
    assert Grossing.objects.get(part=part).description == TYPED
    event = "grossing.recorded" if action == "gross" else "grossing.corrected"
    assert AuditEvent.objects.filter(action=event, actor=assistant).exists()


def test_correction_with_field_error_refreshes_procedure_and_keeps_revision(
    client, assistant, supervisor, case, parts, grossed, excision
):
    part = parts[0]
    for procedure_id, code, wording in (
        (part.procedure_id, "PUNCH", "First example wording."),
        (excision.pk, "EXCISION", "Second example wording."),
    ):
        create_snippet(
            supervisor,
            scope=Scope.SHARED,
            target=Target.GROSS,
            code=code,
            procedure_id=procedure_id,
            text=wording,
        )

    client.force_login(assistant)
    url = reverse("histology:correct", args=[case.pk, part.pk])
    opened = client.get(url)
    assert opened.context["gross_snippets"] == {"PUNCH": "First example wording."}
    revision = opened.context["form"]["expected_revision"].value()
    data = gross_post(
        part,
        description=TYPED,
        inking="Example inking",
        decalcification="Example decalcification",
        expected_revision=revision,
        reason="",
    )
    change_procedure(supervisor, part, excision)

    before = (Grossing.objects.count(), Block.objects.count(), AuditEvent.objects.count())
    refused = client.post(url, data)
    assert refused.status_code == 200
    assert refused.context["part"].procedure == excision.name
    assert refused.context["gross_snippets"] == {"EXCISION": "Second example wording."}
    form = refused.context["form"]
    assert form.has_error("reason", "required")
    assert len(form.non_field_errors()) == 1
    assert CHANGED in form.non_field_errors()[0]
    assert form["expected_procedure_id"].value() == str(excision.pk)
    assert form["expected_revision"].value() == str(revision)
    for field in ("description", "inking", "decalcification"):
        assert form[field].value() == data[field]
    saved = Grossing.objects.get(pk=grossed.pk)
    assert saved.revision == grossed.revision
    assert saved.description == grossed.description
    assert (Grossing.objects.count(), Block.objects.count(), AuditEvent.objects.count()) == before

    data.update(
        expected_procedure_id=form["expected_procedure_id"].value(),
        expected_revision=form["expected_revision"].value(),
        reason="Example correction reason.",
    )
    assert client.post(url, data).status_code == 302
    saved.refresh_from_db()
    assert saved.revision == revision + 1
    assert saved.description == TYPED
    assert saved.inking == data["inking"]
    assert saved.decalcification == data["decalcification"]
    assert AuditEvent.objects.count() == before[2] + 1
    event = AuditEvent.objects.get(action="grossing.corrected")
    assert event.actor == assistant and event.reason == data["reason"]

    stale = client.post(url, {**data, "description": "Another example note."})
    assert stale.status_code == 200
    assert b"changed by someone else" in stale.content
    saved.refresh_from_db()
    assert saved.revision == revision + 1 and saved.description == TYPED
    assert AuditEvent.objects.count() == before[2] + 1


@pytest.mark.parametrize("evidence", ["", "invalid"])
def test_unverifiable_evidence_keeps_typing_and_refuses_save(
    client, assistant, case, parts, evidence
):
    part = parts[0]
    client.force_login(assistant)
    url = reverse("histology:gross", args=[case.pk, part.pk])
    data = gross_post(part, "Example block", description=TYPED, expected_procedure_id=evidence)
    refused = client.post(url, data)
    assert refused.status_code == 200
    assert b"This form could not confirm the procedure." in refused.content
    form = refused.context["form"]
    assert form["description"].value() == TYPED
    assert form["expected_procedure_id"].value() == str(part.procedure_id)
    assert not Grossing.objects.exists()


def test_add_block_after_procedure_change_redraws_with_notice(
    client, assistant, supervisor, case, parts, excision
):
    part = parts[0]
    client.force_login(assistant)
    url = reverse("histology:gross", args=[case.pk, part.pk])
    data = gross_post(part, "Example block", add_block="1", description=TYPED)
    change_procedure(supervisor, part, excision)

    response = client.post(url, data)
    assert response.status_code == 200
    assert CHANGED.encode() in response.content
    assert response.context["form"]["expected_procedure_id"].value() == str(excision.pk)
    assert response.context["form"]["description"].value() == TYPED
    assert response.context["formset"].total_form_count() == 2
    assert not Grossing.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action", ["gross", "correct"])
def test_save_waiting_on_a_procedure_correction_rechecks_under_lock(
    assistant, supervisor, case, parts, grossed, excision, action
):
    part = parts[1] if action == "gross" else parts[0]
    data = {
        "actor": assistant,
        "case_id": case.pk,
        "part_id": part.pk,
        "expected_procedure_id": part.procedure_id,
        "description": TYPED,
        "submission": "entire",
        "tissue_kept": False,
    }
    if action == "gross":
        service = gross_part
        data["blocks"] = ["Example block"]
    else:
        service = correct_grossing
        data.update(expected_revision=1, reason="Example reason.", inking="", decalcification="")

    with transaction.atomic():
        change_procedure(supervisor, part, excision)
        count = AuditEvent.objects.count()
        saver = Worker(lambda: service(**data)).start()
        assert waiting(saver, seconds=0.5)
    refusal = saver.join()
    assert isinstance(refusal, ValidationError)
    assert CHANGED in refusal.messages[0]
    assert Grossing.objects.count() == 1 and Block.objects.count() == 2
    grossed.refresh_from_db()
    assert grossed.revision == 1
    assert AuditEvent.objects.count() == count
