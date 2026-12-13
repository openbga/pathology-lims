"""Cytology activity keeps the author and patient from each recording and visit."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from access_review import activity, selectors
from access_review.models import Finding
from cases import corrections
from cases.days import laboratory_date
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core import access
from core.models import AccessRecord, AuditEvent
from cytology.models import PartRecord
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from cytology.tests.screen_helpers import checked_direct as checked_direct
from cytology.tests.screen_helpers import details, screen
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.tests.conftest import he as he
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.test_cytology_release import FIRST, NOTE, SECOND
from reports.tests.test_cytology_release import ready as ready

from .test_activity import DEFAULT
from .test_merges import entries, event_key
from .test_pages import url
from .test_signing import form_for

pytestmark = pytest.mark.django_db
PART = "cytology.partrecord"
SCREEN = "cytology.screening"
NOTES = "Synthetic internal screening notes."
REVISED = "Synthetic revised screening notes."
ADEQUACY = "Synthetic corrected part wording."
REASON = "Synthetic correction reason kept in clinical history."


def test_each_recording_and_case_read_keep_the_patient_at_that_step(
    client,
    reader,
    supervisor,
    pathologist,
    screener,
    cyto_case,
    cyto_parts,
    checked_direct,
    patient,
    other_patient,
    duplicate,
    monkeypatch,
):
    case = cyto_case
    part = cyto_parts[0]
    recorded = PartRecord.objects.get(part=part)
    screened = screen(screener, case, notes=NOTES)
    first = AuditEvent.objects.get(object_type=SCREEN, object_id=str(screened.pk))
    real_write = access.write

    def write_after_move(request, notes):
        assert len(notes) == 1 and notes[0].patient_at_read_id == patient.pk
        moved = move(supervisor, case.pk, other_patient)
        assert moved.recorded_at == first.occurred_at
        real_write(request, notes)

    client.force_login(pathologist)
    address = reverse("cytology:preparation", args=[case.pk, "slide", checked_direct.pk])
    with monkeypatch.context() as patch:
        patch.setattr(corrections, "_next_in_history", lambda _case: (first.occurred_at, 1))
        patch.setattr(access, "write", write_after_move)
        visit = client.get(address)
    assert visit.status_code == 200 and "no-store" in visit["Cache-Control"]

    middle_part = details(screener, part, ADEQUACY, REASON)
    middle = screen(screener, case, reason=REASON)
    client.force_login(screener)
    visit_middle = client.get(address)
    assert visit_middle.status_code == 200
    merge(supervisor, duplicate, other_patient)

    kept_part = details(screener, part, "Synthetic last part wording.", REASON)
    kept = screen(screener, case, reason=REASON)
    corrected = screen(screener, case, action="correct", notes=REVISED, reason=REASON)
    voided = screen(screener, case, action="void", reason=REASON)
    visit_kept = client.get(address)
    assert visit_kept.status_code == 200

    expected = (
        (
            patient,
            {event_key("cytology.part_recorded", recorded), ("change", str(first.pk))},
            pathologist,
            visit,
        ),
        (
            other_patient,
            {
                event_key("cytology.part_corrected", middle_part),
                event_key("cytology.screened", middle),
            },
            screener,
            visit_middle,
        ),
        (
            duplicate,
            {
                event_key("cytology.part_corrected", kept_part),
                event_key("cytology.screened", kept),
                event_key("cytology.screening_corrected", corrected),
                event_key("cytology.screening_voided", voided),
            },
            screener,
            visit_kept,
        ),
    )
    for owner, wanted, visitor, response in expected:
        scope = {"patient": owner.pk}
        changes = {
            **entries(reader, **scope, record_type=PART),
            **entries(reader, **scope, record_type=SCREEN),
        }
        assert changes.keys() == wanted
        access_record = AccessRecord.objects.get(request_ref=response["X-Request-ID"])
        assert access_record.patient_at_read_id == owner.pk
        read_key = "read", str(access_record.pk)
        got = entries(reader, **scope, record_type="cases.case", source="read")
        assert got.keys() == {read_key}
        for key, row in (changes | got).items():
            actor = visitor if key == read_key else screener
            assert row["person_id"] == actor.pk and row["person"] == actor.username
            assert row["case_id"] == case.pk and row["case_number"] == case.number
            assert row["patient"]["number"] == owner.number and not row["inferred"]
            assert row["previous"] is None
            for value in (owner.family_name, part.site_text, NOTES, REVISED, ADEQUACY, REASON):
                assert value not in str(row)


def test_review_signs_safe_cytology_and_existing_material_and_diagnosis_entries(
    client, reader, screener, patient, ready, a_case
):
    page = url("patient", patient.pk) + "?source=change&per_page=100"
    with pytest.raises(PermissionDenied):
        entries(screener, patient=patient.pk, record_type=SCREEN)
    client.force_login(screener)
    assert client.get(page).status_code == 403

    client.force_login(reader)
    shown = client.get(page)
    assert "no-store" in shown["Cache-Control"]
    assert b'id="patient-name"' not in shown.content
    path, posted, facts = form_for(client, page)
    by_type = {}
    for row in facts["rows"]:
        assert row["patient"]["pk"] == patient.pk and not row["inferred"]
        by_type.setdefault(row["type"], []).append(row)
    for kind, count in (
        (PART, 2),
        (SCREEN, 3),
        ("histology.block", 1),
        ("histology.slide", 13),
        ("signout.diagnosis", 1),
    ):
        rows = by_type[kind]
        assert len(rows) == count
        assert {row["case_number"] for row in rows} == {ready.number}
    assert {row["case_number"] for row in by_type["cases.case"]} == {ready.number, a_case.number}

    later = screen(screener, ready, action="correct", notes=REVISED, reason=REASON)
    assert event_key("cytology.screening_corrected", later) in entries(
        reader, patient=patient.pk, record_type=SCREEN
    )
    signed = client.post(path, posted)
    finding = Finding.objects.get()
    assert signed.status_code == 302 and finding.rows == len(facts["rows"])
    assert selectors.signed_facts(reader, finding)["rows"] == facts["rows"]
    response = client.get(signed["Location"])
    assert response.status_code == 200 and ready.number.encode() in response.content
    for value in (
        FIRST,
        SECOND,
        NOTE,
        REVISED,
        REASON,
        "318.00700",
        "Synthetic block.",
        "Example grouped finding.",
        patient.family_name,
    ):
        assert value.splitlines()[0] not in str(facts)
        assert value.splitlines()[0] not in finding.signature.content
        assert value.splitlines()[0].encode() not in response.content


def test_exact_scope_and_query_count_with_many_part_entries(reader, screener, patient, cyto_parts):
    part = cyto_parts[0]
    original = details(screener, part)
    event = AuditEvent.objects.get(object_type=PART, object_id=str(original.pk))
    day = laboratory_date(event.occurred_at)
    scope = DEFAULT | {"patient": patient.pk, "source": "change", "record_type": PART}

    def collect(filters):
        with CaptureQueriesContext(connection) as queries:
            total = activity.count(reader, filters)
            rows = selectors.selection(reader, filters)["rows"]
        return total, rows, len(queries)

    first_count, first, first_queries = collect(scope)
    assert first_count == len(first) == 1
    assert first[0]["at"] == selectors.instant(event.occurred_at)
    for index in range(40):
        details(screener, part, f"Synthetic part wording {index}.", REASON)
    total, first_page, queries = collect(scope)
    assert total == 41 and len(first_page) == 25 and queries == first_queries
    assert len(selectors.selection(reader, scope | {"page": 2})["rows"]) == 16
    exact = scope | {"person": screener.pk, "record": str(original.pk)}
    assert collect(exact | {"date_from": day.isoformat(), "date_to": day.isoformat()})[:2] == (
        1,
        first,
    )
    assert activity.count(reader, exact | {"date_from": (day + timedelta(days=1)).isoformat()}) == 0
    assert activity.count(reader, exact | {"date_to": (day - timedelta(days=1)).isoformat()}) == 0
