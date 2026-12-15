"""The return pages show, review and revise exactly one consultation's physical receipts."""

from dataclasses import replace
from datetime import timedelta
from re import findall, fullmatch
from unittest.mock import patch

import pytest
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from access_review.tests.conftest import reader as reader
from access_review.tests.conftest import review_grant as review_grant
from cases.days import laboratory_date
from cases.models import Case
from cases.services import accession_case
from cases.tests.issued import move_case
from consultations import return_evidence, return_selectors, return_views, returns
from consultations.models import ReturnAction, ReturnBatch, ReturnRevision
from core.models import AccessKind, AccessRecord, AuditEvent
from custody.models import Action, CustodyEvent
from custody.tests.helpers import edit
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from patients.services import update_patient
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import sign
from reports.tests.conftest import signer as signer
from reports.tests.consultations import LOCAL, diagnose
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

from .arrivals import MARKING, REFERENCE, item
from .arrivals import consultation_args as consultation_args
from .return_helpers import cancel, commit_checks, submit
from .return_helpers import mixed as mixed
from .return_helpers import outside as outside

pytestmark = pytest.mark.django_db


def url(name, case, batch=None):
    args = [case.pk]
    if batch is not None:
        args.append(batch.pk)
    return reverse(f"consultation_returns:{name}", args=args)


def choose(client, case, outside, *lines):
    form = client.get(url("select", case)).context["form"]
    chosen = lines or (value for value, _ in form.fields["line_ids"].choices)
    return {
        "token": form["token"].value(),
        "line_ids": list(chosen),
        "location_revision_id": outside.revisions.get(revision=outside.revision).pk,
    }


def reviewed(client, case, selection):
    answer = client.post(url("review", case), selection)
    assert answer.context["reviewed"], answer.content.decode()
    form = answer.context["form"]
    return {
        "token": form["token"].value(),
        "selection_token": form["selection_token"].value(),
        "line_ids": form["line_ids"].value(),
        "location_revision_id": form["location_revision_id"].value(),
        "confirmed": "on",
        "returned_on": laboratory_date(timezone.now()).isoformat(),
        "carrier": "Example carrier",
    }


def assert_private(page, case):
    assert "no-store" in page.headers["Cache-Control"]
    html = page.content.decode()
    for value in (case.patient.family_name, "Example outside wording", MARKING.strip(), REFERENCE):
        assert value not in html


def assert_access(page, case, actor, kind=AccessKind.RECORD):
    assert AccessRecord.objects.filter(
        request_ref=page.headers["X-Request-ID"],
        account=actor,
        patient_at_read_id=case.patient_id,
        kind=kind,
        object_id=str(case.pk),
        object_type="cases.case",
    ).exists()


def assert_opaque_claim(token, actor, action, case, *, batch=None, handler=None):
    scope, submission, reading, handler_id = signing.loads(token, salt=return_evidence.SALT)
    assert scope == [actor.pk, action, case.pk, batch]
    assert fullmatch(r"[0-9a-f]{32}", submission)
    assert fullmatch(r"[0-9a-f]{64}", reading)
    assert handler_id == handler
    return reading


def test_patient_revision_invalidates_opaque_return_evidence(
    client, mixed, outside, supervisor, billing, patient
):
    cancel(supervisor, mixed)
    mixed = Case.objects.get(pk=mixed.pk)
    client.force_login(supervisor)
    before = return_selectors.options(supervisor, mixed.pk)
    selection = choose(client, mixed, outside)
    payload = reviewed(client, mixed, selection)
    confirmation = client.post(url("review", mixed), {**payload, "confirmed": ""})
    assert confirmation.context["reviewed"]
    assert b"Selected received items" in confirmation.content
    assert_private(confirmation, mixed)
    assert_access(confirmation, mixed, supervisor)
    original = submit(supervisor, mixed, outside)

    changed_name = "Zzreturnpatientcorrection"
    updated = update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        reason="Correct synthetic patient spelling.",
        family_name=changed_name,
    )
    assert updated.revision != patient.revision
    assert Case.objects.get(pk=mixed.pk).revision == mixed.revision
    after = return_selectors.options(supervisor, mixed.pk)
    assert before == replace(after, token=before.token)
    assert assert_opaque_claim(before.token, supervisor, "select", mixed) != assert_opaque_claim(
        after.token, supervisor, "select", mixed
    )
    with pytest.raises(ValidationError) as refused:
        returns.record(**original)
    assert refused.value.code == "changed"
    stale_selection = client.post(url("review", mixed), selection)
    stale_review = client.post(url("review", mixed), payload)
    for response in (stale_selection, stale_review):
        assert response.status_code == 200
        assert response.context["blocked"] == return_evidence.CHANGED
        assert_private(response, mixed)
        assert_access(response, mixed, supervisor)
        assert changed_name.encode() not in response.content
    assert not stale_review.context["reviewed"]
    assert stale_review.context["form"]["carrier"].value() == payload["carrier"]
    assert not ReturnRevision.objects.exists()
    assert not CustodyEvent.objects.filter(action=Action.SENT).exists()
    assert not AuditEvent.objects.filter(action="consultation.returned").exists()

    fresh = submit(supervisor, mixed, outside)
    assert assert_opaque_claim(
        original["token"], supervisor, ReturnAction.RETURNED, mixed
    ) != assert_opaque_claim(fresh["token"], supervisor, ReturnAction.RETURNED, mixed)
    with CaptureQueriesContext(connection) as refused_queries, pytest.raises(PermissionDenied):
        returns.record(**(fresh | {"actor": billing}))
    assert not any('"patients_patient"' in query["sql"] for query in refused_queries)
    with CaptureQueriesContext(connection) as queries:
        saved = returns.record(**fresh)
    [lock] = [query["sql"] for query in queries if 'FROM "patients_patient"' in query["sql"]]
    assert lock.startswith('SELECT "id" FROM "patients_patient" WHERE "id" = ANY(')
    assert lock.endswith('ORDER BY "id" FOR SHARE')
    assert findall(r"\b\d+\b", lock) == [str(patient.pk)]
    assert set(findall(r'"patients_patient"\."([^"]+)"', " ".join(q["sql"] for q in queries))) == {
        "id",
        "revision",
    }
    assert saved.revisions.get().patient_id == patient.pk

    [recorded] = return_selectors.options(supervisor, mixed.pk).batches
    before_change = {
        "correct": {
            "token": recorded.correct_token,
            "returned_on": recorded.current.returned_on.isoformat(),
            "carrier": "Example revised courier",
            "reason": "Correct the synthetic carrier entry.",
        },
        "void": {"token": recorded.void_token, "reason": "Example mistaken entry."},
    }
    update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=updated.revision,
        reason="Correct synthetic given name.",
        given_names="Qqreturnpatientcorrection",
    )
    assert returns.record(**fresh).pk == saved.pk
    [current] = return_selectors.options(supervisor, mixed.pk).batches
    assert recorded == replace(
        current, correct_token=recorded.correct_token, void_token=recorded.void_token
    )
    for route, action, token, handler in (
        ("correct", ReturnAction.CORRECTED, current.correct_token, None),
        ("void", ReturnAction.VOIDED, current.void_token, supervisor.pk),
    ):
        old = before_change[route]
        assert assert_opaque_claim(
            old["token"], supervisor, action, mixed, batch=saved.pk, handler=handler
        ) != assert_opaque_claim(token, supervisor, action, mixed, batch=saved.pk, handler=handler)
        blocked = client.post(url(route, mixed, saved), old)
        assert blocked.status_code == 200
        assert blocked.context["blocked"] == return_evidence.CHANGED
        assert blocked.context["batch"].current == current.current
        assert_private(blocked, mixed)
        assert_access(blocked, mixed, supervisor)
    assert saved.revisions.count() == 1
    assert not AuditEvent.objects.filter(
        action__in=("consultation.return_corrected", "consultation.return_voided")
    ).exists()
    history = client.get(url("inventory", mixed))
    assert fresh["carrier"].encode() in history.content
    assert_private(history, mixed)
    assert_access(history, mixed, supervisor, AccessKind.HISTORY)
    shown = str((before, after, current, history.context["page"], confirmation.context["reviewed"]))
    for value in (
        patient.family_name,
        patient.given_names,
        patient.birth_date.isoformat(),
        changed_name,
        "Qqreturnpatientcorrection",
        "patient__revision",
        "patient_revision",
    ):
        assert value not in shown and value.encode() not in confirmation.content + history.content
    commit_checks()


def test_signed_patient_move_rebinds_return_review_and_preserves_activity(
    client, mixed, outside, supervisor, reason, patient, other_patient, reader, make_user, clinic
):
    mixed = Case.objects.get(pk=mixed.pk)
    first = mixed.parts.get(sequence=1)
    decided(supervisor, raised(supervisor, mixed, reason, first), "reject", reviewed_material=True)
    original = submit(supervisor, mixed, outside)
    batch = returns.record(**original)
    client.force_login(supervisor)
    before = client.get(url("inventory", mixed))
    assert_access(before, mixed, supervisor, AccessKind.HISTORY)
    assert b"Recorded return 1" in before.content
    correction = url("correct", mixed, batch)
    form = client.get(correction).context["form"]
    payload = {
        "token": form["token"].value(),
        "returned_on": original["returned_on"].isoformat(),
        "carrier": "Example recorded carrier correction",
        "reason": "Replace the invented shipment entry wording.",
    }

    move_case(
        actor=supervisor,
        case_id=mixed.pk,
        to_patient=other_patient.pk,
        reason="Correct the synthetic patient match.",
    )
    mixed.refresh_from_db()
    assert mixed.patient_id == other_patient.pk
    with pytest.raises(ValidationError) as refused:
        returns.record(**original)
    assert refused.value.code == "changed"
    stale = client.post(correction, payload)
    assert stale.context["blocked"] == return_evidence.CHANGED
    assert stale.context["form"]["carrier"].value() == payload["carrier"]
    assert_access(stale, mixed, supervisor)
    assert batch.revisions.count() == 1
    current = client.get(correction)
    assert payload["token"] != current.context["form"]["token"].value()
    payload["token"] = current.context["form"]["token"].value()
    assert (
        b"Correct return details" in current.content
        and original["carrier"].encode() in current.content
    )
    assert client.post(correction, payload).status_code == 302
    after = client.get(url("inventory", mixed))
    assert_access(after, mixed, supervisor, AccessKind.HISTORY)
    assert (
        payload["carrier"].encode() in after.content
        and original["carrier"].encode() in after.content
    )
    assert list(batch.revisions.order_by("sequence").values_list("patient_id", flat=True)) == [
        patient.pk,
        other_patient.pk,
    ]
    commit_checks()

    client.force_login(reader)
    activity = []
    for subject, action in ((patient, "Recorded"), (other_patient, "Corrected")):
        response = client.get(reverse("access_review:patient", args=[subject.pk]))
        activity.append(response)
        assert response.status_code == 200 and "no-store" in response.headers["Cache-Control"]
        [row] = [
            row
            for row in response.context["facts"]["rows"]
            if row["type"] == "consultations.returnrevision"
        ]
        assert row["case_id"] == mixed.pk
        assert row["patient"] == {
            "pk": subject.pk,
            "number": subject.number,
            "is_demonstration": subject.is_demonstration,
        }
        assert row["action"] == f"{action} consultation return"
        assert row["action"].encode() in response.content
        for value in (original["carrier"], payload["carrier"], payload["reason"], payload["token"]):
            assert value not in str(row) and value.encode() not in response.content
    for response in (before, stale, current, after, *activity):
        assert_private(response, mixed)
        for person in (patient, other_patient):
            for value in (person.family_name, person.given_names, person.birth_date.isoformat()):
                assert value.encode() not in response.content

    for organization in (mixed.client, clinic):
        client.force_login(make_user(f"return-client-{organization.pk}", client=organization))
        for response in (
            client.get(url("inventory", mixed)),
            client.get(url("select", mixed)),
            client.get(url("review", mixed)),
            client.get(correction),
            client.get(url("void", mixed, batch)),
            client.get(reverse("access_review:patient", args=[other_patient.pk])),
        ):
            assert response.status_code == 403 and "no-store" in response.headers["Cache-Control"]
            assert mixed.number.encode() not in response.content
            assert not AccessRecord.objects.filter(
                request_ref=response.headers["X-Request-ID"]
            ).exists()


def test_database_date_refusal_keeps_the_reviewed_return(rf, mixed, outside, supervisor):
    cancel(supervisor, mixed)
    args = submit(supervisor, mixed, outside)
    page = return_selectors.options(supervisor, mixed.pk)
    tomorrow = args["returned_on"] + timedelta(days=1)
    data = {
        "selection_token": page.token,
        "token": args["token"],
        "line_ids": args["line_ids"],
        "location_revision_id": args["location_revision_id"],
        "confirmed": "on",
        "returned_on": tomorrow.isoformat(),
        "carrier": args["carrier"],
    }
    request = rf.post(url("review", mixed), data)
    request.user = supervisor
    # Only the application's clock has crossed midnight.
    with patch("consultations.returns.timezone", wraps=timezone) as clock:
        clock.now.return_value = timezone.now() + timedelta(days=1)
        response = return_views.review(request, mixed.pk)
    assert response.status_code == 200
    html = response.content.decode()
    for value in (
        returns.DATE_ERROR,
        data["token"],
        data["selection_token"],
        data["carrier"],
        data["returned_on"],
    ):
        assert value in html
    assert not ReturnBatch.objects.exists() and not ReturnRevision.objects.exists()
    assert not CustodyEvent.objects.filter(action=Action.SENT).exists()
    assert not AuditEvent.objects.filter(action="consultation.returned").exists()
    assert return_selectors.options(supervisor, mixed.pk).owed == page.owed
    assert returns.record(**args).lines.count() == len(page.owed)
    commit_checks()


def test_database_date_refusal_keeps_the_correction_form(rf, mixed, outside, supervisor):
    cancel(supervisor, mixed)
    returns.record(**submit(supervisor, mixed, outside))
    [batch] = return_selectors.options(supervisor, mixed.pk).batches
    data = {
        "token": batch.correct_token,
        "returned_on": (batch.current.returned_on + timedelta(days=1)).isoformat(),
        "carrier": "Revised example courier",
        "reason": "Correct the entry from the original receipt.",
    }
    request = rf.post(url("correct", mixed, batch), data)
    request.user = supervisor
    with patch("consultations.returns.timezone", wraps=timezone) as clock:
        clock.localtime.side_effect = lambda moment, zone: (
            timezone.localtime(moment, zone) + timedelta(days=1)
        )
        response = return_views.change(request, mixed.pk, batch.pk)
    assert response.status_code == 200
    html = response.content.decode()
    assert returns.DATE_ERROR in html and all(value in html for value in data.values())
    assert ReturnRevision.objects.get().pk == batch.current.pk


def test_partial_and_complete_returns_on_rejected_and_cancelled_case(
    client, mixed, outside, supervisor, billing, reason
):
    client.force_login(supervisor)
    mixed = Case.objects.get(pk=mixed.pk)
    first = mixed.parts.get(sequence=1)
    issue = raised(supervisor, mixed, reason, first)
    decided(supervisor, issue, "reject", reviewed_material=True)
    inventory = client.get(url("inventory", mixed))
    assert_private(inventory, mixed)
    assert_access(inventory, mixed, supervisor, AccessKind.HISTORY)
    assert b"No returns recorded" in inventory.content
    assert b"Part rejected" in inventory.content
    assert b"Case still open" in inventory.content
    page = inventory.context["page"]
    assert len(page.owed) == 3
    block, slide = page.actionable
    for material in page.items:
        history_url = reverse("custody:history", args=[mixed.pk, material.kind, material.item_id])
        assert history_url.encode() in inventory.content
        assert client.get(history_url).status_code == 200
    assert (
        f"{reverse('cases:detail', args=[mixed.pk])}#outside-consultation-heading".encode()
        in inventory.content
    )
    selection = choose(client, mixed, outside, block.pk, slide.pk)
    payload = reviewed(client, mixed, selection)
    assert not ReturnBatch.objects.exists()
    incomplete = client.post(url("review", mixed), {**payload, "confirmed": ""})
    assert incomplete.context["form"].has_error("confirmed")
    assert incomplete.context["form"]["token"].value() == payload["token"]
    assert incomplete.context["form"]["carrier"].value() == payload["carrier"]
    assert_private(incomplete, mixed)
    assert_access(incomplete, mixed, supervisor)
    invalid = client.post(
        url("review", mixed),
        {
            **payload,
            "returned_on": (laboratory_date(timezone.now()) + timedelta(days=1)).isoformat(),
        },
    )
    assert invalid.context["form"].has_error("returned_on")
    assert not ReturnBatch.objects.exists()
    assert client.post(url("review", mixed), payload).url == url("inventory", mixed)
    assert client.post(url("review", mixed), payload).url == url("inventory", mixed)
    commit_checks()
    assert ReturnBatch.objects.count() == 1
    assert CustodyEvent.objects.filter(action=Action.SENT).count() == 2

    cancel(supervisor, mixed)
    second = reviewed(client, mixed, choose(client, mixed, outside))
    assert len(second["line_ids"]) == 1
    assert client.post(url("review", mixed), second).status_code == 302
    commit_checks()
    client.force_login(billing)
    done = client.get(url("inventory", mixed))
    assert_private(done, mixed)
    assert_access(done, mixed, billing, AccessKind.HISTORY)
    assert not done.context["page"].owed
    assert b"Case cancelled" in done.content
    assert b"Recorded return 1" in done.content and b"Recorded return 2" in done.content
    for batch in done.context["page"].batches:
        assert f'id="return-{batch.pk}"'.encode() in done.content
        assert f'href="#return-{batch.pk}"'.encode() in done.content
    assert b"Recorded by super" in done.content
    assert b">Record outside material return</a>" not in done.content
    assert b">Record outside material return</button>" not in done.content
    assert all(
        url("void", mixed, batch).encode() not in done.content
        for batch in ReturnBatch.objects.all()
    )
    assert client.get(url("select", mixed)).status_code == 403
    assert client.post(url("review", mixed), second).status_code == 403


def test_stale_location_and_tampered_review_require_new_selection(
    client, mixed, supervisor, outside
):
    cancel(supervisor, mixed)
    client.force_login(supervisor)
    selection = choose(client, mixed, outside)
    forged = client.post(url("review", mixed), {**selection, "line_ids": [2**63]})
    assert forged.context["form"].has_error("line_ids")
    payload = reviewed(client, mixed, selection)
    mismatched = client.post(
        url("review", mixed), {**payload, "line_ids": payload["line_ids"][:-1]}
    )
    assert b"Choose items again" in mismatched.content
    assert (
        b"Selected received items"
        not in mismatched.content.split(b"<main", 1)[-1].split(b"</main>", 1)[0]
    )
    changed = edit(supervisor, outside, name="Changed outside location")
    outside.refresh_from_db()
    assert outside.revision == changed.revision
    stale = client.post(url("review", mixed), payload)
    assert stale.context["blocked"]
    assert stale.context["form"]["carrier"].value() == payload["carrier"]
    assert "no-store" in stale.headers["Cache-Control"]
    assert "Choose items again" in client.post(url("review", mixed), selection).content.decode()
    assert not ReturnBatch.objects.exists()
    assert (
        client.post(
            url("review", mixed), reviewed(client, mixed, choose(client, mixed, outside))
        ).status_code
        == 302
    )


def test_return_correction_void_scoping_and_retired_origin(
    client, mixed, outside, supervisor, accessioner, receiving_location, consultation_args
):
    cancel(supervisor, mixed)
    client.force_login(supervisor)
    payload = reviewed(client, mixed, choose(client, mixed, outside))
    assert client.post(url("review", mixed), payload).status_code == 302
    [batch] = ReturnBatch.objects.all()
    other = accession_case(actor=accessioner, **consultation_args(submitter_reference="EX-OTHER"))
    assert client.get(url("correct", other, batch)).status_code == 404
    assert client.get(url("void", other, batch)).status_code == 404

    correction = url("correct", mixed, batch)
    form = client.get(correction).context["form"]
    change = {
        "token": form["token"].value(),
        "returned_on": payload["returned_on"],
        "carrier": "Example corrected carrier",
        "reason": "Transcription error.",
    }
    assert client.post(correction, {**change, "reason": ""}).context["form"].has_error("reason")
    assert client.post(correction, change).status_code == 302
    assert client.post(correction, change).status_code == 302
    assert ReturnRevision.objects.count() == 2
    assert CustodyEvent.objects.filter(action=Action.SENT).count() == 3
    history = client.get(url("inventory", mixed))
    assert b"Example corrected carrier" in history.content and b"Example carrier" in history.content
    assert b"Transcription error." in history.content

    void = url("void", mixed, batch)
    client.force_login(accessioner)
    assert client.get(void).status_code == 403
    assert client.get(correction).status_code == 403
    client.force_login(supervisor)
    edit(supervisor, receiving_location, is_active=False)
    receiving_location.refresh_from_db()
    assert b"Reactivate the original internal locations" in client.get(void).content
    assert b"Void unavailable" in client.get(url("inventory", mixed)).content
    edit(supervisor, receiving_location, is_active=True)
    form = client.get(void).context["form"]
    decision = {"token": form["token"].value(), "reason": "Shipment entry was made by mistake."}
    assert client.post(void, decision).status_code == 302
    commit_checks()
    restored = client.get(url("inventory", mixed))
    assert len(restored.context["page"].owed) == 3
    assert b"Shipment entry was made by mistake." in restored.content
    assert b"Return voided" in restored.content
    assert CustodyEvent.objects.filter(action=Action.CORRECTED).count() == 3


def test_signed_case_and_staff_scope(
    client,
    consultation_args,
    accessioner,
    supervisor,
    signer,
    lab,
    synthetic_pdf,
    outside,
    referring_lab,
    make_user,
    billing,
    accession_args,
):
    arrived = accession_case(actor=accessioner, **consultation_args())
    signed = Case.objects.get(pk=arrived.pk)
    diagnose(signed, signer, supervisor)
    sign(signer, signed)
    ordinary = accession_case(actor=accessioner, **accession_args())
    client.force_login(supervisor)
    assert b"Signed case" in client.get(url("inventory", signed)).content
    assert client.get(url("inventory", ordinary)).status_code == 404
    assert client.get(url("select", ordinary)).status_code == 404
    assert (
        client.post(
            url("review", signed), reviewed(client, signed, choose(client, signed, outside))
        ).status_code
        == 302
    )
    client.force_login(billing)
    done = client.get(url("inventory", signed))
    assert not done.context["page"].owed
    assert_private(done, signed)
    assert LOCAL.encode() not in done.content
    for actor in (make_user("return-portal", client=referring_lab), make_user("return-no-role")):
        client.force_login(actor)
        for name in ("inventory", "select", "review"):
            response = client.get(url(name, signed))
            assert response.status_code == 403
            assert "no-store" in response.headers["Cache-Control"]
            assert signed.number.encode() not in response.content


def test_inventory_queries_do_not_scale_with_roster(
    client, consultation_args, accessioner, supervisor
):
    client.force_login(supervisor)
    one = accession_case(actor=accessioner, **consultation_args())
    many = accession_case(
        actor=accessioner,
        **consultation_args(items=[item(str(n)) for n in range(12)], submitter_reference="EX-MANY"),
    )
    assert client.get(url("inventory", one)).status_code == 200  # Warm shared page caches.
    with CaptureQueriesContext(connection) as small:
        assert client.get(url("inventory", one)).status_code == 200
    with CaptureQueriesContext(connection) as large:
        assert client.get(url("inventory", many)).status_code == 200
    assert len(large) == len(small)
