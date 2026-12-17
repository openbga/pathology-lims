"""The evidence of the four correction forms against wrong combinations, through the rendered
forms and the services: another operator, record, form or part, a damaged, missing or expired
value, a record changed since, a case moved since, and a choice renamed since (review CC-23). The
independent review's checks, adopted: the evidence now holds a digest of each choice as the form
draws it too. Synthetic data only."""
# ruff: noqa: F811 - pytest supplies the imported fixtures by name.

from datetime import date
from unittest.mock import patch

import pytest
from django.core import signing
from django.core.exceptions import ValidationError
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from cases import corrections
from cases.models import Case, CaseCorrection
from cases.services import accession_case
from cases.tests.test_correction_pages import other  # noqa: F401 - imported pytest fixture
from cases.tests.test_corrections import details_of
from cases.tests.test_rendered_forms_across_staff_actions import compare, controls, third  # noqa: F401
from catalog.services import update_priority, update_procedure, update_sex_value
from core.models import AuditEvent
from patients.models import Patient
from patients.services import create_patient

pytestmark = pytest.mark.django_db
REASON = "Synthetic requisition checked with the receiving laboratory."
FORMS = ("case", "part", "cancel", "move")


def open_form(browser, record, part, destination, kind):
    route = {"case": "correct", "part": "correct-part", "cancel": "cancel", "move": "move"}[kind]
    args = [record.pk, part.pk] if kind == "part" else [record.pk]
    path = reverse("cases:" + route, args=args)
    page = browser.get(path)
    if kind == "move":
        lookup = controls(page)
        lookup.update(patient_lookup=destination.number, find="1")
        offered = browser.post(path, lookup)
        choice = controls(offered)
        assert choice["patient"]
        page = browser.post(path, choice)
        assert page.context["chosen"].pk == destination.pk
    data = controls(page)
    data.update(reason=REASON)
    if kind == "case":
        data["submitter_reference"] = "SYNTHETIC-PROOF-REF"
    elif kind == "part":
        data["containers"] = str(part.containers + 1)
    elif kind == "move":
        data["confirm"] = "on"
    return path, data


def direct(actor, record, part, kind, shown):
    args = dict(actor=actor, case_id=record.pk, shown=shown, reason=REASON)
    if kind == "case":
        return corrections.correct_case(
            **args, **details_of(record, submitter_reference="SYNTHETIC-PROOF-REF")
        )
    if kind == "part":
        return corrections.correct_part(**args, part_id=part.pk, containers=part.containers + 1)
    if kind == "move":
        return corrections.move_case(**args)
    return corrections.cancel_case(**args)


def state(record, part):
    return (
        Case.objects.filter(pk=record.pk)
        .values_list("patient_id", "cancelled_at", "revision", "submitter_reference")
        .get(),
        record.parts.filter(pk=part.pk)
        .values_list("containers", "revision", "container_label")
        .get(),
        CaseCorrection.objects.count(),
        AuditEvent.objects.count(),
    )


@pytest.fixture
def matched_cases(accession_args, supervisor):
    args = accession_args()
    specimen = {**args["parts"][0], "container_label": "Invented paired specimen label"}
    args["parts"] = [dict(specimen), dict(specimen)]
    return [Case.objects.get(pk=accession_case(actor=supervisor, **args).pk) for _ in range(2)]


@pytest.mark.parametrize("kind", FORMS)
@pytest.mark.parametrize("entry", ["page", "service"])
def test_only_current_issued_context_commits(
    entry, kind, client, matched_cases, other, supervisor, make_user
):
    record, peer = matched_cases
    part, sibling = record.parts.order_by("pk")
    peer_part = peer.parts.order_by("pk").first()
    client.force_login(supervisor)
    another = Client()
    another.force_login(make_user("second-synthetic-keeper", "supervisor", grant=True))
    path, valid = open_form(client, record, part, other, kind)
    different_form = "case" if kind != "case" else "cancel"
    evidence = {
        "other operator": open_form(another, record, part, other, kind)[1]["shown"],
        "other case": open_form(client, peer, peer_part, other, kind)[1]["shown"],
        "other form": open_form(client, record, part, other, different_form)[1]["shown"],
        "damaged signature": valid["shown"] + "!",
        "not issued": "empty-synthetic-placeholder",
        "empty": "",
    }
    if kind == "part":
        evidence["other part"] = open_form(client, record, sibling, other, kind)[1]["shown"]
    stamp = int(timezone.now().timestamp()) - 12 * 60 * 60 - 5
    with patch.object(signing.TimestampSigner, "timestamp", return_value=signing.b62_encode(stamp)):
        evidence["expired"] = open_form(client, record, part, other, kind)[1]["shown"]
    initial = state(record, part)
    for reason, shown in evidence.items():
        if entry == "page":
            response = client.post(path, {**valid, "shown": shown})
            assert response.status_code == 200, reason
        else:
            with pytest.raises(ValidationError) as denied:
                direct(supervisor, record, part, kind, shown)
            assert denied.value.error_dict["__all__"][0].code == corrections.CHANGED, reason
        assert state(record, part) == initial, reason
    if entry == "page":
        assert client.post(path, valid).status_code == 302
    else:
        assert (
            direct(supervisor, record, part, kind, valid["shown"]).recorded_by_id == supervisor.pk
        )
    assert CaseCorrection.objects.count() == initial[2] + 1
    assert AuditEvent.objects.count() > initial[3]


@pytest.mark.parametrize("kind", FORMS)
def test_rendered_evidence_carries_only_the_binding_and_keyed_digests(
    kind, client, matched_cases, other, supervisor, patient
):
    record = matched_cases[0]
    part = record.parts.order_by("pk").first()
    client.force_login(supervisor)
    _, data = open_form(client, record, part, other, kind)
    claim = signing.loads(data["shown"], salt=corrections.EVIDENCE_SALT, max_age=12 * 60 * 60)
    expected = {
        "case": record.pk,
        "operator": supervisor.pk,
        "form": kind,
        "revision": record.revision,
        "patient": patient.pk,
    }
    if kind == "part":
        expected.update(part=part.pk, part_revision=part.revision)
    if kind == "move":
        expected.update(patient_revision=patient.revision, to=other.pk, to_revision=other.revision)
    assert all(claim.get(k) == v for k, v in expected.items())
    names = set(claim) - set(expected)
    # The choices as the form draws them (review CC-23): keyed digests too.
    case_choices = {
        "site_row",
        "ordering_clinician_row",
        "priority_row",
        "received_by_row",
        "priority_options",
    }
    part_choices = {"procedure_row", "procedure_options", "fixative_row", "fixative_options"}
    if kind == "case":
        assert names == set(corrections.CASE_COLUMNS.values()) | case_choices
    elif kind == "part":
        assert (
            names
            == {
                "site_text",
                "laterality",
                "procedure",
                "fixative",
                "containers",
                "pieces",
                "removed_at",
                "fixed_at",
                "container_label",
            }
            | part_choices
        )
    elif kind == "move":
        assert names == {"patient_sex", "to_sex"}
    else:
        assert not names
    assert all(len(claim[k]) == 64 and int(claim[k], 16) >= 0 for k in names)
    cleartext = (
        patient.number,
        patient.given_names,
        patient.family_name,
        patient.birth_date.isoformat(),
        other.number,
        other.family_name,
        part.container_label,
    )
    assert all(v not in str(claim) for v in cleartext if v)


@pytest.mark.parametrize("entry", ["page", "service"])
@pytest.mark.parametrize("side", ["source", "destination"])
def test_move_rechecks_the_sex_value_the_supervisor_compared(
    entry, side, client, matched_cases, unknown_sex, supervisor, make_user
):
    record = matched_cases[0]
    created = create_patient(
        actor=supervisor, sex=unknown_sex, family_name="Synthetica", birth_date=date(1980, 4, 9)
    )
    target = Patient.objects.get(pk=created.pk)
    client.force_login(supervisor)
    before = compare(client, record, target)
    data = controls(before)
    assert before.context["chosen"].sex == unknown_sex.name
    admin = make_user("synthetic-catalog-keeper", "admin")
    sex = record.patient.sex if side == "source" else unknown_sex
    update_sex_value(
        actor=admin,
        sex_value_id=sex.pk,
        expected_revision=sex.revision,
        name="Synthetic revised laboratory value",
        reason="Laboratory terminology updated.",
    )
    after = compare(client, record, target)
    row = "current" if side == "source" else "chosen"
    assert after.context[row].sex != before.context[row].sex
    part = record.parts.order_by("pk").first()
    initial = state(record, part)
    if entry == "page":
        client.post(
            reverse("cases:move", args=[record.pk]), {**data, "reason": REASON, "confirm": "on"}
        )
    else:
        try:
            direct(supervisor, record, part, "move", data["shown"])
        except ValidationError as refusal:
            assert refusal.error_dict["__all__"][0].code == corrections.CHANGED
    if side == "destination" and CaseCorrection.objects.filter(case=record).exists():
        event = CaseCorrection.objects.get(case=record, kind="move")
        record.refresh_from_db()
        assert record.sex_label == event.after["sex_label"] == after.context["chosen"].sex
        assert record.sex_label != before.context["chosen"].sex
    assert state(record, part) == initial, "The move committed after a displayed sex value changed."


@pytest.mark.parametrize("entry", ["page", "service"])
@pytest.mark.parametrize("kind", ["case", "part"])
def test_replaced_choice_is_the_one_the_operator_saw_in_the_form(
    kind, entry, client, matched_cases, other, supervisor, make_user, stat, excision
):
    record = matched_cases[0]
    part = record.parts.order_by("pk").first()
    client.force_login(supervisor)
    path, data = open_form(client, record, part, other, kind)
    option = record.priority if kind == "case" else part.procedure
    field = "priority" if kind == "case" else "procedure"
    initial = client.get(path)
    assert option.name.encode() in initial.content
    admin = make_user("synthetic-reference-editor", "admin")
    update = update_priority if kind == "case" else update_procedure
    update(
        actor=admin,
        **{field + "_id": option.pk},
        expected_revision=option.revision,
        reason="Revised terminology on the synthetic requisition.",
        name="Updated synthetic reference name",
    )
    current = client.get(path)
    assert b"Updated synthetic reference name" in current.content
    changed = stat if kind == "case" else excision
    data[field] = str(changed.pk)
    initial_state = state(record, part)
    if entry == "page":
        client.post(path, data)
    else:
        args = dict(actor=supervisor, case_id=record.pk, shown=data["shown"], reason=REASON)
        try:
            if kind == "case":
                corrections.correct_case(**args, **details_of(record, priority=stat.pk))
            else:
                corrections.correct_part(**args, part_id=part.pk, procedure=excision.pk)
        except ValidationError as refusal:
            assert refusal.error_dict["__all__"][0].code == corrections.CHANGED
    event = CaseCorrection.objects.filter(case=record).first()
    if event is not None:
        assert event.before[field + "_name"] == "Updated synthetic reference name"
    assert state(record, part) == initial_state, (
        "Save replaced an option whose displayed name had changed."
    )


@pytest.mark.parametrize("kind", FORMS)
def test_direct_service_requires_the_still_current_state_of_the_rendered_record(
    kind, client, matched_cases, other, supervisor, make_user
):
    record = matched_cases[0]
    part = record.parts.order_by("pk").first()
    client.force_login(supervisor)
    _, old = open_form(client, record, part, other, kind)
    colleague = Client()
    colleague.force_login(make_user("other-requisition-keeper", "supervisor", grant=True))
    edit_kind = "part" if kind == "part" else "case"
    path, edits = open_form(colleague, record, part, other, edit_kind)
    if edit_kind == "part":
        edits["containers"] = str(part.containers + 2)
    else:
        edits["submitter_reference"] = "SYNTH-FRESH-REFERENCE"
    assert colleague.post(path, edits).status_code == 302
    before = state(record, part)
    with pytest.raises(ValidationError) as stale:
        direct(supervisor, record, part, kind, old["shown"])
    assert stale.value.error_dict["__all__"][0].code == corrections.CHANGED
    assert state(record, part) == before


@pytest.mark.parametrize("kind", FORMS)
def test_after_a_move_the_current_patient_is_named_before_a_retry(
    kind, client, matched_cases, other, third, supervisor, make_user
):
    record = matched_cases[0]
    part = record.parts.order_by("pk").first()
    client.force_login(supervisor)
    pending_url, pending = open_form(client, record, part, other, kind)
    operator = Client()
    operator.force_login(make_user("move-review-supervisor", "supervisor", grant=True))
    path, move = open_form(operator, record, part, third, "move")
    assert operator.post(path, move).status_code == 302
    before = state(record, part)
    refused = client.post(pending_url, pending)
    assert refused.status_code == 200
    assert state(record, part) == before
    assert third.number.encode() in refused.content
    assert third.family_name.encode() not in refused.content
    assert third.birth_date.isoformat().encode() not in refused.content
    fresh = controls(refused)
    assert fresh["shown"] != pending["shown"]
    if kind == "move":
        assert "confirm" not in fresh
