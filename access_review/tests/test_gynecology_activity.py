"""Gynecologic changes retain the recording patient without disclosing the history."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from access_review import activity, selectors
from access_review.models import Finding, WorkspaceVisit
from cases.days import laboratory_date
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core.audit import record_event
from core.models import AccessKind, AccessRecord, AuditEvent
from cytology import gynecology
from cytology.gynecology import record_history
from cytology.tests.test_gynecology_history import events, form
from cytology.tests.test_gynecology_history import gynecology_case as gynecology_case
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient

from .test_activity import DEFAULT, read
from .test_cytology_activity_binding import _copies, _key
from .test_merges import entries, event_key
from .test_pages import url
from .test_signing import form_for
from .test_signing import fresh_limits as fresh_limits

pytestmark = pytest.mark.django_db
HISTORY = "cytology.gynecologyhistory"
RECORDED = "cytology.gynecology_recorded"
CORRECTED = "cytology.gynecology_corrected"
REASON = "Synthetic revised answer."
ANSWERS = {
    "last_menstrual_period": "Synthetic period",
    "prior_abnormal_reports": "Synthetic prior report",
    "treatment": "Synthetic treatment",
    "biopsy": "Synthetic biopsy",
    "adjunct_tests": "Synthetic request",
    "other_history": [{"label": "Synthetic question", "value": "Synthetic response"}],
}


def test_each_revision_keeps_its_patient_after_a_move_and_merge(
    reader, accessioner, supervisor, gynecology_case, patient, other_patient, duplicate
):
    case = gynecology_case
    first = record_history(**form(accessioner, case), **ANSWERS)
    move(supervisor, case.pk, other_patient)
    second = record_history(**form(supervisor, case), biopsy="Synthetic revision", reason=REASON)
    merge(supervisor, duplicate, other_patient)
    third = record_history(**form(accessioner, case), reason=REASON)

    for owner, author, action, record in (
        (patient, accessioner, RECORDED, first),
        (other_patient, supervisor, CORRECTED, second),
        (duplicate, accessioner, CORRECTED, third),
    ):
        rows = entries(reader, patient=owner.pk, record_type=HISTORY)
        assert rows.keys() == {event_key(action, record)}
        (row,) = rows.values()
        assert row["patient"]["number"] == owner.number and not row["inferred"]
        assert row["case_id"] == case.pk and row["case_number"] == case.number
        assert row["person_id"] == author.pk and row["key"] == str(record.pk)
        assert owner.family_name not in str(row) and "Synthetic" not in str(row)


def test_only_reviewers_can_open_and_sign_the_safe_facts(
    client, reader, accessioner, gynecology_case, patient, make_user, clinic, review_grant, caplog
):
    case = gynecology_case
    record_history(**form(accessioner, case), **ANSWERS)
    record_history(**form(accessioner, case), reason=REASON)
    page = url("patient", patient.pk) + f"?record_type={HISTORY}"
    portal = make_user("portal", client=clinic)
    unassigned = make_user("no-role")
    for account in (portal, unassigned):
        account.user_permissions.add(review_grant)
    for denied in (portal, unassigned, accessioner):
        with pytest.raises(PermissionDenied):
            entries(denied, patient=patient.pk, record_type=HISTORY)
        client.force_login(denied)
        assert client.get(page).status_code == 403
    assert not WorkspaceVisit.objects.exists() and not AccessRecord.objects.exists()

    caplog.clear()
    client.force_login(reader)
    path, posted, facts = form_for(client, page)
    assert len(facts["rows"]) == 2
    note = AccessRecord.objects.get(account=reader, kind=AccessKind.ACCESS)
    assert note.object_type == "patients.patient" and note.object_id == str(patient.pk)
    saved = client.post(path, posted)
    assert saved.status_code == 302
    finding = Finding.objects.get()
    assert selectors.signed_facts(reader, finding)["rows"] == facts["rows"]
    shown = client.get(saved["Location"])
    assert shown.status_code == 200 and "no-store" in shown["Cache-Control"]
    assert case.number.encode() in shown.content
    for private in (patient.family_name, "Synthetic", "smear"):
        assert private not in str(facts) and private not in finding.signature.content
        assert private.encode() not in shown.content and private not in caplog.text


def test_only_the_original_change_can_link_and_direct_reads_stay_unknown(
    reader, accessioner, supervisor, gynecology_case, patient
):
    first = record_history(**form(accessioner, gynecology_case), **ANSWERS)
    original = events().get()
    saved = _copies(original)
    unknown = {
        _key(AuditEvent.objects.create(**(saved | different)))
        for different in (
            {},
            {"actor_id": supervisor.pk},
            {"action": CORRECTED},
            {"object_id": "0" + str(first.pk)},
            {"object_id": str(2**63)},
            {"object_id": "synthetic-key"},
        )
    }
    wrong = AuditEvent.objects.create(
        **(saved | {"object_type": "cases.case", "object_id": str(gynecology_case.pk)})
    )
    direct = read(accessioner, first, patient_at_read_id=patient.pk)
    unknown.add(("read", str(direct.pk)))
    assert entries(reader, patient=patient.pk, record_type=HISTORY).keys() == {_key(original)}
    rows = entries(reader, record_type=HISTORY)
    assert rows.keys() == unknown | {_key(original)}
    for key in unknown:
        assert rows[key]["patient"] is None and rows[key]["case_id"] is None
    other = entries(reader, record_type="cases.case")[_key(wrong)]
    assert other["patient"] is None and other["case_id"] is None


@pytest.mark.parametrize(
    "change", ["reason", "before", "number", "answer", "preparations", "restore"]
)
def test_only_a_sole_exact_audit_binds_after_restore(
    reader, accessioner, gynecology_case, patient, monkeypatch, change
):
    record_history(**form(accessioner, gynecology_case))

    def restored(**values):
        # Distinct transaction IDs simulate a logical restore.
        with transaction.atomic():
            if change == "reason":
                values["reason"] = ""
            elif change == "before":
                values["before"] = {"case": gynecology_case.pk}
            elif change == "number":
                values["after"]["number"] = 2.0
            elif change == "answer":
                values["after"]["other_history"] = []
            elif change == "preparations":
                values["after"]["preparations"] = {}
            return record_event(**values)

    # Roll back the simulated restore and the trigger state together.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(
            "ALTER TABLE cytology_gynecologyhistory DISABLE TRIGGER cytology_gynecology_audited"
        )
        monkeypatch.setattr(gynecology, "record_event", restored)
        row = record_history(**form(accessioner, gynecology_case), **ANSWERS, reason=REASON)
        event = events().get(action=CORRECTED)
        day = laboratory_date(event.occurred_at).isoformat()
        scope = {"record_type": HISTORY, "record": str(row.pk), "date_from": day}
        if change == "restore":
            assert entries(reader, **scope, patient=patient.pk).keys() == {_key(event)}
            # An incomplete candidate outside the filter still makes the match ambiguous.
            AuditEvent.objects.create(
                **(
                    _copies(event)
                    | {"after": {}, "occurred_at": event.occurred_at - timedelta(days=2)}
                )
            )
        assert not entries(reader, **scope, patient=patient.pk)
        (unlinked,) = entries(reader, **scope).values()
        assert unlinked["patient"] is None and unlinked["case_id"] is None
        transaction.set_rollback(True)


def test_history_paging_and_filters_keep_a_fixed_query_count(
    reader, accessioner, gynecology_case, patient
):
    scope = DEFAULT | {"patient": patient.pk, "record_type": HISTORY, "source": "change"}

    def collect():
        with CaptureQueriesContext(connection) as queries:
            total = activity.count(reader, scope)
            rows = selectors.selection(reader, scope)["rows"]
        return total, rows, len(queries)

    first = record_history(**form(accessioner, gynecology_case))
    total, original, budget = collect()
    assert total == len(original) == 1
    for index in range(25):
        record_history(**form(accessioner, gynecology_case), treatment=str(index), reason=REASON)
    total, rows, count = collect()
    assert total == 26 and len(rows) == 25 and count == budget
    assert selectors.selection(reader, scope | {"page": 2})["rows"] == original
    exact = scope | {"record": str(first.pk), "person": accessioner.pk}
    assert selectors.selection(reader, exact)["rows"] == original
    assert activity.count(reader, exact | {"person": reader.pk}) == 0
