"""Only verified primary screening changes carry their recorded case and patient links."""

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
from cytology import primary
from cytology.gynecology import record_history
from cytology.tests.conftest import screener as screener
from cytology.tests.primary_helpers import choices, grant, ready_case, screen
from cytology.tests.test_gynecology_history import form as history_form
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.tests.conftest import he as he

from .test_activity import DEFAULT, read
from .test_cytology_activity_binding import _copies, _key
from .test_merges import entries, event_key
from .test_pages import url
from .test_signing import form_for
from .test_signing import fresh_limits as fresh_limits

pytestmark = pytest.mark.django_db
SCREEN = "cytology.gynecologyscreen"
RECORDED = "cytology.primary_screened"
CORRECTED = "cytology.primary_corrected"
VOIDED = "cytology.primary_voided"
REASON = "Synthetic reason listed only in the change history."


@pytest.fixture
def case(accessioner, accession_args, screener, histotechnologist, he):
    return ready_case(accessioner, accession_args, screener, histotechnologist, he, parts=1)


@pytest.fixture
def selections(supervisor):
    return choices(supervisor, suffix="-TRACE-EXAMPLE")


def test_events_keep_their_recording_case_patient_and_actor(
    case, selections, screener, reader, supervisor, patient, other_patient, duplicate, make_user
):
    next_screener = make_user("another-screener", "cytotechnologist")
    changed = choices(supervisor, suffix="-SECOND")
    first = screen(screener, case, *selections)
    move(supervisor, case.pk, other_patient)
    second = screen(next_screener, case, *selections, reason=REASON)
    corrected = screen(next_screener, case, *changed, action="correct", reason=REASON)
    merge(supervisor, duplicate, other_patient)
    third = screen(screener, case, *selections, reason=REASON)
    voided = screen(screener, case, action="void", reason=REASON)

    for owner, author, records in (
        (patient, screener, [(RECORDED, first)]),
        (other_patient, next_screener, [(RECORDED, second), (CORRECTED, corrected)]),
        (duplicate, screener, [(RECORDED, third), (VOIDED, voided)]),
    ):
        results = entries(reader, patient=owner.pk, record_type=SCREEN)
        expected = {event_key(action, record): record for action, record in records}
        assert results.keys() == expected.keys()
        for key, record in expected.items():
            row = results[key]
            assert row["patient"]["number"] == owner.number and not row["inferred"]
            assert row["case_id"] == case.pk and row["case_number"] == case.number
            assert row["person_id"] == author.pk and row["key"] == str(record.pk)


def test_review_requires_grant_and_signs_only_the_activity_facts(
    client,
    case,
    selections,
    screener,
    reader,
    supervisor,
    patient,
    accessioner,
    clinic,
    make_user,
    review_grant,
    caplog,
):
    answer = "Synthetic requisition response for this review."
    record_history(**history_form(accessioner, case), biopsy=answer, reason=REASON)
    release_decision = grant(supervisor, screener)
    updated = choices(supervisor, suffix="-LATER-EXAMPLE")
    screen(screener, case, *selections)
    screen(screener, case, *updated, action="correct", reason=REASON)
    screen(screener, case, action="void", reason=REASON)
    page = url("patient", patient.pk) + f"?record_type={SCREEN}"
    portal = make_user("primary-portal", client=clinic)
    unassigned = make_user("primary-no-staff-role")
    for account in (portal, unassigned):
        account.user_permissions.add(review_grant)
    for account in (portal, unassigned, screener):
        with pytest.raises(PermissionDenied):
            entries(account, record_type=SCREEN)
        client.force_login(account)
        assert client.get(page).status_code == 403
    assert not WorkspaceVisit.objects.exists() and not AccessRecord.objects.exists()

    caplog.clear()
    client.force_login(reader)
    assert client.post(url("reveal", patient.pk)).status_code == 403
    path, posted, facts = form_for(client, page)
    assert [row["action"] for row in facts["rows"]] == [
        "Cytology primary voided",
        "Cytology primary corrected",
        "Cytology primary screened",
    ]
    note = AccessRecord.objects.get(account=reader, kind=AccessKind.ACCESS)
    assert note.object_type == "patients.patient" and note.object_id == str(patient.pk)
    saved = client.post(path, posted)
    assert saved.status_code == 302
    finding = Finding.objects.get()
    assert selectors.signed_facts(reader, finding)["rows"] == facts["rows"]
    shown = client.get(saved["Location"])
    assert shown.status_code == 200 and "no-store" in shown["Cache-Control"]
    assert case.number.encode() in shown.content and patient.number.encode() in shown.content
    for private in (
        patient.family_name,
        answer,
        REASON,
        release_decision.reason,
        *(value for choice in (*selections, *updated) for value in (choice.code, choice.wording)),
    ):
        assert private not in str(facts) and private not in finding.signature.content
        assert private.encode() not in shown.content and private not in caplog.text


def test_forged_and_malformed_changes_and_direct_reads_cannot_take_the_link(
    case,
    selections,
    screener,
    reader,
    supervisor,
    patient,
):
    record = screen(screener, case, *selections)
    original = AuditEvent.objects.get(object_type=SCREEN, object_id=str(record.pk))
    saved = _copies(original)
    unknown = {
        _key(AuditEvent.objects.create(**(saved | different)))
        for different in (
            {},
            {"actor_id": supervisor.pk},
            {"action": VOIDED},
            {"object_id": "0" + saved["object_id"]},
            {"object_id": str(2**63)},
            {"object_id": "synthetic-key"},
        )
    }
    wrong = AuditEvent.objects.create(
        **(saved | {"object_type": "cases.case", "object_id": str(case.pk)})
    )
    direct = read(screener, record, patient_at_read_id=patient.pk)
    unknown.add(("read", str(direct.pk)))
    assert entries(reader, record_type=SCREEN, patient=patient.pk).keys() == {_key(original)}
    rows = entries(reader, record_type=SCREEN)
    assert rows.keys() == unknown | {_key(original)}
    for key in unknown:
        assert rows[key]["patient"] is None and rows[key]["case_id"] is None
    other = entries(reader, record_type="cases.case", record=str(case.pk))[_key(wrong)]
    assert other["patient"] is None and other["case_id"] is None


def test_two_candidates_in_the_recording_transaction_cannot_link(
    case,
    selections,
    screener,
    reader,
    patient,
    monkeypatch,
):
    def twice(**values):
        record_event(**values)
        record_event(**(values | {"after": {}}))

    monkeypatch.setattr(primary, "record_event", twice)
    record = screen(screener, case, *selections)
    scope = {"record_type": SCREEN, "record": str(record.pk)}
    assert not entries(reader, **scope, patient=patient.pk)
    rows = entries(reader, **scope)
    assert len(rows) == 2
    assert all(row["patient"] is None and row["case_id"] is None for row in rows.values())


@pytest.mark.parametrize(
    "change", ["reason", "before", "case", "number", "previous", "extra", "restore"]
)
def test_restored_audit_needs_a_sole_exact_match(
    case,
    selections,
    screener,
    supervisor,
    reader,
    patient,
    monkeypatch,
    change,
):
    screen(screener, case, *selections)
    updated = choices(supervisor, suffix="-UPDATED")

    def restored(**values):
        if change == "reason":
            values["reason"] = "A different synthetic reason."
        elif change == "before":
            values["before"] = {"case": case.pk}
        elif change == "case":
            values["after"]["case"] = case.pk + 1
        elif change == "number":
            values["after"]["number"] = 2.0
        elif change == "previous":
            values["after"]["previous"] = None
        elif change == "extra":
            values["after"]["synthetic"] = "extra field"
        # A savepoint supplies a different row transaction ID, as a restore can.
        with transaction.atomic():
            return record_event(**values)

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(
            "ALTER TABLE cytology_gynecologyscreen DISABLE TRIGGER cytology_primary_audited"
        )
        monkeypatch.setattr(primary, "record_event", restored)
        record = screen(screener, case, *updated, action="correct", reason=REASON)
        event = AuditEvent.objects.get(object_type=SCREEN, object_id=str(record.pk))
        day = laboratory_date(event.occurred_at).isoformat()
        scope = {"record_type": SCREEN, "record": str(record.pk), "date_from": day, "date_to": day}
        if change == "restore":
            assert entries(reader, **scope, patient=patient.pk).keys() == {_key(event)}
            AuditEvent.objects.create(
                **(
                    _copies(event)
                    | {"after": {}, "occurred_at": event.occurred_at - timedelta(days=2)}
                )
            )
        assert not entries(reader, **scope, patient=patient.pk)
        (row,) = entries(reader, **scope).values()
        assert row["patient"] is None and row["case_id"] is None
        transaction.set_rollback(True)


def test_paging_and_record_search_use_the_same_attribution(
    client,
    case,
    selections,
    screener,
    supervisor,
    reader,
    patient,
):
    second = choices(supervisor, suffix="-ALTERNATE")
    scope = DEFAULT | {"record_type": SCREEN, "patient": patient.pk, "source": "change"}

    def collect():
        with CaptureQueriesContext(connection) as queries:
            total = activity.count(reader, scope)
            rows = selectors.selection(reader, scope)["rows"]
        return total, rows, len(queries)

    first = screen(screener, case, *selections)
    total, original, budget = collect()
    assert total == len(original) == 1
    for index in range(25):
        offered = second if index % 2 == 0 else selections
        screen(screener, case, *offered, action="correct", reason=REASON)
    total, rows, query_count = collect()
    assert total == 26 and len(rows) == 25 and query_count == budget
    assert selectors.selection(reader, scope | {"page": 2})["rows"] == original

    client.force_login(reader)
    search = {
        "record_type": SCREEN,
        "record": first.pk,
        "person": screener.pk,
        "patient": patient.pk,
    }
    match = client.get(url("workspace"), search)
    assert match.context["facts"]["rows"] == original
    miss = client.get(url("workspace"), search | {"person": reader.pk})
    assert not miss.context["page_obj"]
