"""Access review keeps rescreening actions with their recorded patient and audit event."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from access_review import activity, selectors
from access_review.models import Finding, WorkspaceVisit
from accounts.models import CapabilityEnd
from accounts.roles import RESCREEN_CYTOLOGY_CAPABILITY
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core.models import AccessKind, AccessRecord, AuditEvent
from cytology.rescreen import mark_higher_risk, review
from cytology.tests.conftest import screener as screener
from cytology.tests.primary_helpers import choices, ready_case, screen
from cytology.tests.rescreen_helpers import authorize, configure, decide, draw, rescreen
from cytology.tests.test_workload_selectors import supervision_grant as supervision_grant
from cytology.tests.test_workload_selectors import workload_supervisor as workload_supervisor
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.tests.conftest import he as he

from .test_activity import DEFAULT, read
from .test_cytology_activity_binding import _copies, _key
from .test_merges import entries
from .test_pages import url
from .test_signing import form_for
from .test_signing import fresh_limits as fresh_limits

pytestmark = pytest.mark.django_db
MARK = "cytology.rescreenmark"
RESULT = "cytology.rescreenresult"
DECISION = "cytology.rescreendecision"
REASON = "Synthetic explanation reserved for the rescreening work record."


@pytest.fixture
def review_case(accessioner, accession_args, screener, histotechnologist, he, make_user):
    configure(make_user("activity-policy-admin", "admin"), 100)
    return ready_case(accessioner, accession_args, screener, histotechnologist, he, parts=1)


@pytest.fixture
def rescreener(make_user):
    return authorize(make_user("activity-rescreener", "billing"))


@pytest.fixture
def selections(supervisor):
    interpretation, adequacy = choices(supervisor, suffix="-RESCREEN-PRIMARY")
    alternative, _ = choices(supervisor, suffix="-RESCREEN-OTHER")
    return interpretation, adequacy, alternative


def mark(actor, case):
    return mark_higher_risk(
        actor=actor, case_id=case.pk, evidence=review(actor, case.pk).mark_evidence, reason=REASON
    )


def test_history_follows_the_patient_and_actor_at_each_action(
    review_case,
    selections,
    reader,
    screener,
    rescreener,
    supervisor,
    workload_supervisor,
    patient,
    other_patient,
    duplicate,
):
    primary, adequacy, alternative = selections
    case = review_case
    screen(screener, case, primary, adequacy)
    marked = mark(screener, case)
    draw(rescreener, case)
    first = rescreen(rescreener, case)
    case_read = read(rescreener, case, patient_at_read_id=patient.pk)

    move(supervisor, case.pk, other_patient)
    screen(screener, case, primary, adequacy, reason=REASON)
    second = rescreen(rescreener, case)
    corrected = rescreen(rescreener, case, alternative, action="correct", reason=REASON)
    decision = decide(workload_supervisor, case, primary, reason=REASON)
    revised = decide(workload_supervisor, case, alternative, reason=REASON)
    voided = rescreen(rescreener, case, action="void", reason=REASON)

    merge(supervisor, duplicate, other_patient)
    screen(screener, case, primary, adequacy, reason=REASON)
    third = rescreen(rescreener, case, alternative, reason=REASON)
    replacement = decide(workload_supervisor, case, alternative, reason=REASON)
    assert revised.previous_id == decision.pk and revised.result_id == decision.result_id
    assert replacement.previous_id == revised.pk and replacement.result_id == third.pk
    assert replacement.audit_event.after == {"case": case.pk, "number": 3, "previous": revised.pk}
    rescreener.user_permissions.remove(
        rescreener.user_permissions.get(codename=RESCREEN_CYTOLOGY_CAPABILITY)
    )

    for owner, expected in (
        (patient, [(marked, "Recorded rescreen mark"), (first, "Recorded rescreen result")]),
        (
            other_patient,
            [
                (second, "Recorded rescreen result"),
                (corrected, "Corrected rescreen result"),
                (decision, "Recorded supervisory rescreen decision"),
                (revised, "Corrected supervisory rescreen decision"),
                (voided, "Voided rescreen result"),
            ],
        ),
        (
            duplicate,
            [
                (third, "Recorded rescreen result"),
                (replacement, "Recorded supervisory rescreen decision"),
            ],
        ),
    ):
        for record_type in (MARK, RESULT, DECISION):
            rows = entries(reader, patient=owner.pk, source="change", record_type=record_type)
            expected_type = {
                ("change", str(record.audit_event_id)): (record, label)
                for record, label in expected
                if record._meta.label_lower == record_type
            }
            assert rows.keys() == expected_type.keys()
            for key, (record, label) in expected_type.items():
                row = rows[key]
                assert row["action"] == label
                assert row["patient"]["number"] == owner.number and not row["inferred"]
                assert row["case_number"] == case.number and row["case_id"] == case.pk
                assert row["person_id"] == record.recorded_by_id and row["key"] == str(record.pk)

    person_scope = {"person": rescreener.pk, "record_type": RESULT, "source": "change"}
    assert entries(reader, **person_scope).keys() == {
        ("change", str(record.audit_event_id))
        for record in (first, second, corrected, voided, third)
    }
    read_scope = {
        "person": rescreener.pk,
        "kind": AccessKind.RECORD,
        "source": "read",
        "record_type": "cases.case",
    }
    assert entries(reader, **read_scope, patient=patient.pk).keys() == {("read", str(case_read.pk))}
    assert not entries(reader, **read_scope, patient=other_patient.pk)
    assert not entries(reader, **read_scope, patient=duplicate.pk)


def test_only_the_exact_bound_event_can_name_a_case_or_patient(
    review_case, selections, reader, screener, rescreener, workload_supervisor, patient, supervisor
):
    primary, adequacy, alternative = selections
    screen(screener, review_case, primary, adequacy)
    marked = mark(screener, review_case)
    drawn = draw(rescreener, review_case)
    result = rescreen(rescreener, review_case, alternative)
    decision = decide(workload_supervisor, review_case)

    for record in (marked, result, decision):
        event = record.audit_event
        copy = _copies(event)
        bogus = {
            _key(AuditEvent.objects.create(**(copy | changes)))
            for changes in (
                {},
                {"actor_id": supervisor.pk},
                {"action": "cytology.rescreenpolicy"},
                {"after": copy["after"] | {"private": REASON}},
                {"object_id": "0" + copy["object_id"]},
            )
        }
        direct = read(rescreener, record, patient_at_read_id=patient.pk)
        bogus.add(("read", str(direct.pk)))
        rows = entries(reader, record_type=event.object_type)
        assert rows.keys() == bogus | {_key(event)}
        assert entries(reader, patient=patient.pk, record_type=event.object_type).keys() == {
            _key(event)
        }
        for key in bogus:
            assert rows[key]["case_id"] is None and rows[key]["patient"] is None
        assert REASON not in str(rows)
    for record_type in (drawn._meta.label_lower, "cytology.rescreenenrollment"):
        assert not entries(reader, patient=patient.pk, record_type=record_type)
        assert all(
            row["case_id"] is None and row["patient"] is None
            for row in entries(reader, record_type=record_type).values()
        )


def test_signed_results_are_redacted_and_require_an_active_review_grant(
    client,
    review_case,
    selections,
    reader,
    screener,
    rescreener,
    patient,
    make_user,
    clinic,
    review_grant,
    fresh_limits,
    caplog,
):
    primary, adequacy, alternative = selections
    screen(screener, review_case, primary, adequacy)
    draw(rescreener, review_case)
    result = rescreen(rescreener, review_case, alternative, reason=REASON)
    scope = DEFAULT | {"patient": patient.pk, "record_type": RESULT}
    page = url("patient", patient.pk) + f"?record_type={RESULT}"
    portal = make_user("rescreen-activity-portal", client=clinic)
    portal.user_permissions.add(review_grant)
    for account in (portal, rescreener):
        with pytest.raises(PermissionDenied):
            selectors.selection(account, scope)
        client.force_login(account)
        assert client.get(page).status_code == 403
    assert not WorkspaceVisit.objects.exists() and not AccessRecord.objects.exists()

    caplog.clear()
    client.force_login(reader)
    assert client.post(url("reveal", patient.pk)).status_code == 403
    path, posted, facts = form_for(client, page)
    (row,) = facts["rows"]
    assert row["action"] == "Recorded rescreen result" and row["record"] == "Rescreen result"
    assert row["id"] == str(result.audit_event_id)
    assert result.audit_event.before == {} and result.audit_event.reason == ""
    assert result.audit_event.after == {"case": review_case.pk, "number": 1, "previous": None}
    response = client.post(path, posted)
    assert response.status_code == 302
    finding = Finding.objects.get()
    assert selectors.signed_facts(reader, finding)["rows"] == facts["rows"]
    shown = client.get(response["Location"])
    assert shown.status_code == 200 and "no-store" in shown["Cache-Control"]
    assert review_case.number.encode() in shown.content and patient.number.encode() in shown.content
    for private in (
        patient.family_name,
        REASON,
        primary.code,
        primary.wording,
        alternative.code,
        alternative.wording,
    ):
        assert private not in str(facts) and private not in finding.signature.content
        assert private.encode() not in shown.content and private not in caplog.text

    CapabilityEnd.objects.create(
        user=reader, permission=review_grant, ends_at=timezone.now() - timedelta(hours=1)
    )
    with pytest.raises(PermissionDenied):
        activity.count(reader, scope)
    assert client.get(page).status_code == 403
    assert client.get(response["Location"]).status_code == 403


def test_result_query_count_and_exact_record_filter_stay_bounded(
    client, review_case, selections, reader, screener, rescreener, patient
):
    primary, adequacy, alternative = selections
    screen(screener, review_case, primary, adequacy)
    draw(rescreener, review_case)
    first = rescreen(rescreener, review_case)
    scope = DEFAULT | {"record_type": RESULT, "patient": patient.pk, "source": "change"}

    def collect():
        with CaptureQueriesContext(connection) as queries:
            total = activity.count(reader, scope)
            rows = selectors.selection(reader, scope)["rows"]
        return total, rows, len(queries)

    total, original, budget = collect()
    assert total == len(original) == 1
    for index in range(25):
        choice = primary if index % 2 else alternative
        rescreen(rescreener, review_case, choice, action="correct", reason=REASON)
    total, rows, query_count = collect()
    assert total == 26 and len(rows) == 25 and query_count == budget
    assert selectors.selection(reader, scope | {"page": 2})["rows"] == original

    client.force_login(reader)
    report = url("person", rescreener.pk)
    search = {"record_type": RESULT, "record": first.pk, "patient": patient.pk}
    assert client.get(report, search).context["facts"]["rows"] == original
    assert not client.get(url("person", reader.pk), search).context["page_obj"]


def test_decision_history_query_count_stays_bounded(
    review_case, selections, reader, screener, rescreener, workload_supervisor, patient
):
    primary, adequacy, alternative = selections
    screen(screener, review_case, primary, adequacy)
    draw(rescreener, review_case)
    rescreen(rescreener, review_case, alternative)
    decide(workload_supervisor, review_case, primary)
    scope = DEFAULT | {"record_type": DECISION, "patient": patient.pk, "source": "change"}

    def collect():
        with CaptureQueriesContext(connection) as queries:
            total = activity.count(reader, scope)
            rows = selectors.selection(reader, scope)["rows"]
        return total, rows, len(queries)

    total, original, budget = collect()
    assert total == len(original) == 1
    assert original[0]["action"] == "Recorded supervisory rescreen decision"
    for index in range(25):
        choice = primary if index % 2 else alternative
        decide(workload_supervisor, review_case, choice)
    total, rows, query_count = collect()
    assert total == 26 and len(rows) == 25 and query_count == budget
    assert {row["action"] for row in rows} == {"Corrected supervisory rescreen decision"}
    assert selectors.selection(reader, scope | {"page": 2})["rows"] == original
