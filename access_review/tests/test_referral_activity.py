"""Each send-out change and its handovers keep the patient recorded at that step."""

import pytest
from django.core.exceptions import PermissionDenied

from access_review import activity, selectors, services
from access_review.models import Finding
from cases import corrections
from cases.days import laboratory_date
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import identifier, merge
from core import access
from core.models import AccessKind, AuditEvent
from custody import events
from custody.models import CustodyEvent
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from referrals import dispatch, dispatch_selectors, returns
from referrals.tests.test_dispatch import correction, decision, scanning, sending
from referrals.tests.test_dispatch import inside as inside
from referrals.tests.test_dispatch import outside as outside
from stations.tests.conftest import *  # noqa: F403 - the direct slide and block

from .test_activity import DEFAULT
from .test_merges import entries, event_key
from .test_pages import url
from .test_signing import form_for

pytestmark = pytest.mark.django_db
REVISION = "referrals.dispatchrevision"
ATTEMPT = "referrals.returnattempt"
CUSTODY = "custody.custodyevent"
MISMATCH = "Synthetic mismatched input"
UPDATED = "Synthetic revised study"


def test_each_change_follows_its_own_patient_through_a_tied_move_and_merge(
    rf,
    reader,
    histotechnologist,
    supervisor,
    case,
    material,
    outside,
    inside,
    patient,
    other_patient,
    duplicate,
    monkeypatch,
    django_assert_num_queries,
):
    actor = histotechnologist
    args = sending(actor, case, outside, material.direct)
    request = dispatch.send(**args)
    first = request.revisions.get()
    sent = request.lines.get().sent
    page = rf.get("/")
    page.user = actor
    dispatch_selectors.note(page, actor, case.pk)
    (visit,) = access.noted(page)
    assert visit.kind == AccessKind.HISTORY
    with monkeypatch.context() as patch:
        patch.setattr(corrections, "_next_in_history", lambda _case: (sent.occurred_at, 1))
        moved = move(supervisor, case.pk, other_patient)
    assert moved.recorded_at == sent.occurred_at
    access.write(page)
    changed = dispatch.correct(**correction(actor, request, test=UPDATED))
    missed = returns.scan(**(scanning(actor, request, inside) | {"identifier": MISMATCH}))
    cancelled = dispatch.cancel(**decision(actor, request, "cancel"))
    merge(supervisor, duplicate, other_patient)
    matched = returns.scan(**scanning(actor, request, inside))

    expected = {
        patient.pk: {
            event_key("referrals.sent", first),
            event_key(events.RECORDED, sent),
            ("read", str(visit.pk)),
        },
        other_patient.pk: {
            event_key("referrals.corrected", changed),
            event_key("referrals.mismatch", missed),
            event_key("referrals.cancelled", cancelled),
        },
        duplicate.pk: {
            event_key("referrals.matched", matched),
            event_key(events.RECORDED, matched.returned),
        },
    }
    keys = set().union(*expected.values())
    for owner, wanted in expected.items():
        with django_assert_num_queries(10):
            rows = entries(reader, patient=owner, person=actor.pk)
        assert rows.keys() & keys == wanted
        for key in wanted:
            row = rows[key]
            assert row["patient"]["pk"] == owner and not row["inferred"]
            assert row["case_id"] == case.pk and row["case_number"] == case.number
            for private in (
                patient.family_name,
                other_patient.family_name,
                duplicate.family_name,
                MISMATCH,
                UPDATED,
                first.test.strip(),
                first.carrier,
                first.tracking_number,
                changed.reason,
                outside.name,
                inside.name,
                matched.review_digest,
            ):
                assert private not in str(row)
    assert CustodyEvent.objects.count() == 2
    event = AuditEvent.objects.get(action="referrals.mismatch")
    day = laboratory_date(event.occurred_at).isoformat()
    scope = dict(record_type=ATTEMPT, record=str(missed.pk), date_from=day, date_to=day)
    (row,) = entries(reader, **scope).values()
    assert row["id"] == str(event.pk) and row["at"] == selectors.instant(event.occurred_at)
    assert row["patient"]["pk"] == other_patient.pk


def test_each_void_handover_keeps_the_patient_and_actor_of_the_correction(
    reader,
    supervisor,
    histotechnologist,
    case,
    material,
    outside,
    patient,
    other_patient,
):
    request = dispatch.send(
        **sending(histotechnologist, case, outside, material.block, material.direct)
    )
    move(supervisor, case.pk, other_patient)
    void = dispatch.void(**decision(supervisor, request, "void"))
    move(supervisor, case.pk, patient)
    sent = entries(reader, patient=patient.pk, record_type=CUSTODY)
    restored = entries(reader, patient=other_patient.pk, record_type=CUSTODY)
    assert len(sent) == len(restored) == 2
    assert entries(reader, patient=other_patient.pk, record_type=REVISION).keys() == {
        event_key("referrals.voided", void)
    }
    for line in request.lines.all():
        handover = CustodyEvent.objects.get(previous=line.sent)
        assert handover.handler == histotechnologist and handover.handled_at == line.sent.handled_at
        for group, event, actor in (
            (sent, line.sent, histotechnologist),
            (restored, handover, supervisor),
        ):
            row = group[event_key(events.RECORDED, event)]
            assert row["person_id"] == actor.pk and not row["inferred"]
            assert void.reason not in str(row)


def test_only_the_bound_audit_can_name_the_patient_or_case(
    reader,
    histotechnologist,
    supervisor,
    case,
    material,
    outside,
    inside,
    patient,
):
    request = dispatch.send(**sending(histotechnologist, case, outside, material.direct))
    returned = returns.scan(**scanning(histotechnologist, request, inside))
    for record in (request.revisions.get(), returned, request.lines.get().sent, returned.returned):
        label = record._meta.label_lower
        event = AuditEvent.objects.get(object_type=label, object_id=str(record.pk))
        saved = dict(
            object_type=label,
            object_id=str(record.pk),
            action=event.action,
            actor=histotechnologist,
            after=event.after,
            occurred_at=event.occurred_at,
        )
        forged = {
            ("change", str(AuditEvent.objects.create(**(saved | changed)).pk))
            for changed in (
                {"actor": supervisor},
                {"action": "referrals.mismatch"},
                {"object_id": f"0{record.pk}"},
                {"object_id": str(2**63)},
                {"after": event.after | {"case": case.pk + 1}},
                {"before": event.after},
                {"reason": "Unrelated change."},
                {},  # Same clock and payload, different transaction.
            )
        }
        scope = {"record_type": label, "source": "change"}
        actual = ("change", str(event.pk))
        attributed = entries(reader, patient=patient.pk, **scope)
        assert actual in attributed and forged.isdisjoint(attributed)
        all_rows = entries(reader, **scope)
        assert all_rows[actual] == attributed[actual]
        assert all(
            all_rows[k]["case_id"] is None and all_rows[k]["patient"] is None for k in forged
        )


def test_referral_action_with_an_unrelated_target_cannot_inherit_its_patient(
    reader,
    supervisor,
    case,
    patient,
    mrn,
):
    number = identifier(patient, mrn, "EXAMPLE-032", supervisor)
    for target in (case, patient, number):
        event = AuditEvent.objects.create(
            actor=supervisor,
            action="referrals.sent",
            object_type=target._meta.label_lower,
            object_id=str(target.pk),
            after={"case": case.pk, "patient": patient.pk},
        )
        scope = {"record_type": event.object_type, "record": event.object_id}
        key = ("change", str(event.pk))
        assert key not in entries(reader, patient=patient.pk, **scope)
        row = entries(reader, **scope)[key]
        assert row["case_id"] is None and row["patient"] is None


def test_ambiguous_audits_in_the_same_transaction_stay_unassigned(
    reader,
    supervisor,
    case,
    material,
    outside,
    patient,
    monkeypatch,
):
    record = dispatch.record_event

    def duplicate_event(**values):
        record(**values)
        record(**values)

    monkeypatch.setattr(dispatch, "record_event", duplicate_event)
    dispatch.send(**sending(supervisor, case, outside, material.block))
    assert not entries(reader, record_type=REVISION, patient=patient.pk)
    rows = entries(reader, record_type=REVISION)
    assert len(rows) == 2
    assert all(row["case_id"] is None and row["patient"] is None for row in rows.values())


@pytest.mark.confirmation
def test_only_a_reviewer_can_sign_the_exact_safe_entries(
    client,
    reader,
    supervisor,
    case,
    material,
    outside,
    patient,
    other_patient,
    make_user,
    review_grant,
    clinic,
):
    request = dispatch.send(**sending(supervisor, case, outside, material.block))
    first = request.revisions.get()
    scope = {"record_type": REVISION, "patient": patient.pk}
    page = url("patient", patient.pk) + f"?record_type={REVISION}"
    portal = make_user("portal-referral", "supervisor", client=clinic)
    portal.user_permissions.add(review_grant)
    for denied in (supervisor, portal):
        with pytest.raises(PermissionDenied):
            activity.count(denied, DEFAULT | scope)
        with pytest.raises(PermissionDenied):
            selectors.selection(denied, DEFAULT | scope)
        client.force_login(denied)
        assert client.get(page).status_code == 403

    client.force_login(reader)
    path, posted, facts = form_for(client, page)
    (row,) = facts["rows"]
    assert row["case_number"] == case.number and row["patient"]["number"] == patient.number
    move(supervisor, case.pk, other_patient)
    dispatch.correct(**correction(supervisor, request, test=UPDATED))
    assert client.post(path, posted).status_code == 302
    finding = Finding.objects.get()
    saved = AuditEvent.objects.get(action=services.SIGNED)
    response = client.get(url("finding", finding.pk))
    assert response.status_code == 200 and response.context["facts"]["rows"] == [row]
    for private in (
        first.test.strip(),
        first.tracking_number,
        first.carrier,
        outside.name,
        UPDATED,
        patient.family_name,
        other_patient.number,
    ):
        assert private not in str(facts)
        assert private not in finding.signature.content
        assert private not in response.content.decode()
        assert private not in str(saved.after)
