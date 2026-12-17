"""Administrative part details and stale submissions through the real access and case locks."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from decimal import Decimal
from functools import partial

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from accounts.acting import close_access
from accounts.models import User
from cases.tests.issued import move_case
from cases.tests.test_correction_services import cancel, correct, correct_part
from catalog.services import create_reason
from core.models import AuditEvent
from cytology.models import PartRecord
from cytology.parts import part_records, record_part
from histology.tests.helpers import accession_case
from patients.services import create_patient
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from requisitions.tests.helpers import decided, raised

pytestmark = pytest.mark.django_db


def form(user, case, index=0):
    row = part_records(user, case.pk)[index]
    return {"actor": user, "case_id": case.pk, "part_id": row.part_id, "evidence": row.evidence}


def events():
    return AuditEvent.objects.filter(object_type="cytology.partrecord")


def test_exact_values_history_and_attribution(screener, cyto_case, cyto_parts, make_user):
    first, second = part_records(screener, cyto_case.pk)
    assert [first.part_id, second.part_id] == [p.pk for p in cyto_parts]
    assert first.current is second.current is None
    assert first.site_text == cyto_parts[0].site_text and first.evidence != second.evidence
    assert first.part_revision == cyto_parts[0].revision

    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    entered = record_part(**form(screener, cyto_case), volume="000.0900")
    assert entered.volume == "000.0900" and entered.volume_value == Decimal("0.09")
    assert entered.adequacy == "" and entered.number == 1 and entered.previous_id is None
    before = PartRecord.objects.values().get()
    admin = make_user("author", "admin", first_name="Example", last_name="Recorder")
    wording = "Local wording\n第二行"
    next_row = record_part(
        **form(admin, cyto_case), volume="000.0900", adequacy=wording, reason="Added wording."
    )
    assert next_row.recorded_at >= entered.recorded_at
    assert next_row.number == 2 and next_row.previous == entered
    assert next_row.recorded_by == admin and next_row.recorder == "Example Recorder"
    assert PartRecord.objects.values().get(pk=entered.pk) == before
    original, correction = events().order_by("occurred_at")
    assert original.actor == screener and original.action == "cytology.part_recorded"
    assert original.after["volume"] == "000.0900" and original.reason == ""
    assert correction.actor == admin and correction.action == "cytology.part_corrected"
    assert correction.reason == "Added wording." and correction.before == {}
    assert correction.object_id == str(next_row.pk)
    assert correction.after == {
        "case": cyto_case.pk,
        "part": first.part_id,
        "case_revision": cyto_case.revision,
        "part_revision": first.part_revision,
        "number": 2,
        "previous": entered.pk,
        "volume": "000.0900",
        "adequacy": wording,
    }
    assert correction.occurred_at >= next_row.recorded_at
    User.objects.filter(pk=admin.pk).update(first_name="Changed")
    read, other = part_records(screener, cyto_case.pk)
    assert read.current == read.history[0] and [e.pk for e in read.history] == [
        next_row.pk,
        entered.pk,
    ]
    assert read.current.recorder == "Example Recorder"
    assert not other.history and other.current is None

    unknown = record_part(**form(screener, cyto_case, 1), adequacy="Part two")
    assert unknown.volume == "" and unknown.volume_value is None
    cleared = record_part(**form(screener, cyto_case, 1), reason="Entered on the wrong part.")
    assert cleared.volume_value is None and cleared.adequacy == "" and cleared.previous == unknown


def test_volume_precision_and_empty_or_malformed_facts(screener, cyto_case):
    data = form(screener, cyto_case)
    for bad in (
        1,
        1.2,
        True,
        None,
        Decimal("0.50"),
        "-0",
        "-1",
        "NaN",
        "Infinity",
        "3e-4",
        ".4",
        "1.",
        "1,1",
        "1 0",
        "１２",
        "1.0000001",
        "1000000000000",
        "3\x00",
        "\ud800",
    ):
        with pytest.raises(ValidationError) as refusal:
            record_part(**data, volume=bad, adequacy="Example")
        assert "volume" in refusal.value.message_dict
    for bad in ("", " ", "\u00a0", True, None, "bad\x00", "\ud800", "a" * 2001):
        with pytest.raises(ValidationError):
            record_part(**data, adequacy=bad)
    assert not PartRecord.objects.exists() and not events().exists()
    for value in ("0", "000.000000", "999999999999.999999"):
        saved = record_part(
            **form(screener, cyto_case), volume=value, reason="" if value == "0" else "Correction."
        )
        assert saved.volume_value == Decimal(value) and saved.volume == value


def test_replaying_changing_scope_or_editing_without_a_change_is_refused(
    screener, cyto_case, cyto_parts, accessioner, accession_args, nongyn, make_user
):
    data = form(screener, cyto_case)
    other = accession_case(actor=accessioner, **accession_args(case_type=nongyn))
    ordinary = accession_case(actor=accessioner, **accession_args())
    assert not part_records(screener, ordinary.pk)
    for changed in (
        {"part_id": cyto_parts[1].pk},
        {"case_id": other.pk},
        {"part_id": other.parts.get().pk},
        {"part_id": True},
        {"case_id": 2**63},
        {"actor": make_user("other", "cytotechnologist")},
        {"case_id": ordinary.pk, "part_id": ordinary.parts.get().pk},
        {"evidence": None},
        {"evidence": "\ud800" * 64},
        {"evidence": "0" * 64},
    ):
        with pytest.raises(ValidationError):
            record_part(**(data | changed), volume="0")
    saved = record_part(**data, volume="0")
    with pytest.raises(ValidationError) as stale:
        record_part(**data, volume="1", reason="Already recorded.")
    assert stale.value.code == "stale"
    fresh = form(screener, cyto_case)
    for reason in ("", " ", "x" * 1001, "\x00"):
        with pytest.raises(ValidationError) as missing:
            record_part(**fresh, volume="1", reason=reason)
        assert "reason" in missing.value.message_dict
    with pytest.raises(ValidationError) as same:
        record_part(**fresh, volume="0", reason="Unchanged.")
    assert same.value.code == "unchanged"
    assert PartRecord.objects.get() == saved and events().count() == 1


def test_read_and_write_roles_are_checked_against_current_membership(
    screener, cyto_case, supervisor, pathologist, make_user, clinic, billing
):
    data = form(screener, cyto_case)
    record_part(**data, adequacy="Local entry")
    for reader in (supervisor, pathologist, make_user("assistant", "pathologists_assistant")):
        first = part_records(reader, cyto_case.pk)[0]
        assert not first.evidence and first.current.adequacy == "Local entry"
        with pytest.raises(PermissionDenied):
            record_part(**(data | {"actor": reader}), volume="1")
    stale = User.objects.get(pk=screener.pk)
    screener.groups.clear()
    deactivated = make_user("deactivated", "cytotechnologist")
    User.objects.filter(pk=deactivated.pk).update(is_active=False)
    for denied in (
        stale,
        deactivated,
        billing,
        AnonymousUser(),
        make_user("portal", client=clinic),
        make_user("owner", is_staff=True, is_superuser=True),
    ):
        with pytest.raises(PermissionDenied):
            part_records(denied, cyto_case.pk)
        with pytest.raises(PermissionDenied):
            record_part(**(data | {"actor": denied}), volume="1")
    assert events().count() == PartRecord.objects.count() == 1


def test_source_is_the_current_part_and_corrections_invalidate_open_forms(
    screener, cyto_case, cyto_parts, accessioner, stat
):
    part = cyto_parts[0]
    first = record_part(**form(screener, cyto_case), adequacy="Wording")
    old_source = form(screener, cyto_case)
    correct_part(accessioner, cyto_case, part, site_text="Revised source")
    with pytest.raises(ValidationError) as moved:
        record_part(**old_source, volume="3", reason="Changed")
    assert moved.value.code == "stale"
    refreshed = part_records(screener, cyto_case.pk)[0]
    assert refreshed.site_text == "Revised source"
    assert refreshed.current.pk == first.pk and refreshed.part_revision > first.part_revision
    assert cyto_case.corrections.get().before["site_text"] == part.site_text
    old_case = form(screener, cyto_case)
    correct(accessioner, cyto_case, details={"priority": stat.pk})
    with pytest.raises(ValidationError) as changed:
        record_part(**old_case, volume="3", reason="Changed")
    assert changed.value.code == "stale"
    fresh = record_part(**form(screener, cyto_case), volume="3", reason="Changed")
    assert (
        fresh.part_revision == refreshed.part_revision and fresh.case_revision > first.case_revision
    )
    assert events().count() == 2


def test_issue_hold_rejection_and_closure_preserve_readable_history(
    cyto_case, cyto_parts, accessioner, screener, supervisor
):
    reason = create_reason(actor=supervisor, code="REQUEST", name="Review requested")
    old = form(screener, cyto_case)
    issue = raised(accessioner, cyto_case, reason, cyto_parts[0])
    with pytest.raises(ValidationError) as stale:
        record_part(**old, volume="2")
    assert stale.value.code == "stale"
    first = record_part(**form(screener, cyto_case), volume="2")
    next_form = form(screener, cyto_case)
    decided(accessioner, issue, "reject", reviewed_material=True)
    with pytest.raises(ValidationError) as refused:
        record_part(**next_form, volume="3", reason="Review")
    assert refused.value.code == "rejected"
    unavailable, open_part = part_records(screener, cyto_case.pk)
    assert unavailable.rejected and not unavailable.evidence and unavailable.current.pk == first.pk
    assert open_part.evidence
    opened = form(screener, cyto_case, 1)
    cancel(accessioner, cyto_case)
    with pytest.raises(ValidationError) as closed:
        record_part(**opened, volume="1")
    assert closed.value.code == "closed"
    history = part_records(screener, cyto_case.pk)
    assert not any(row.evidence for row in history) and history[0].current.pk == first.pk
    assert events().count() == 1


def test_part_history_uses_the_recording_key_across_moves(
    cyto_case, screener, supervisor, patient, female
):
    def move(key):
        move_case(
            actor=supervisor, case_id=cyto_case.pk, to_patient=key, reason="Correct the link."
        )

    first = record_part(**form(screener, cyto_case), volume="2")
    old = form(screener, cyto_case)
    other = create_patient(actor=supervisor, sex=female, family_name="Synthetic-Other")
    move(other.pk)
    with pytest.raises(ValidationError):
        record_part(**old, volume="3", reason="Changed.")
    move(patient.pk)
    with pytest.raises(ValidationError):
        record_part(**old, volume="3", reason="Still stale.")
    move(other.pk)
    second = record_part(**form(screener, cyto_case), volume="3", reason="Entered again.")
    first.refresh_from_db()
    assert first.patient_id == patient.pk and second.patient_id == other.pk
    shown = asdict(part_records(screener, cyto_case.pk)[0])
    assert [row["pk"] for row in shown["history"]] == [second.pk, first.pk]
    for private in ("patient_id", patient.family_name, "Synthetic-Other", "container_label"):
        assert private not in repr(shown)
        assert private not in repr(list(events().values("before", "after", "reason")))


def test_history_does_not_query_per_part_or_revision(screener, accession_args, accessioner, nongyn):
    counts = []
    for size in (1, 40):
        first = accession_args()["parts"][0]
        case = accession_case(
            actor=accessioner, **accession_args(case_type=nongyn, parts=[first] * size)
        )
        record_part(**form(screener, case), volume="0.3")
        if size > 1:
            record_part(**form(screener, case, 1), volume="0.4")
        with CaptureQueriesContext(connection) as queries:
            assert len(part_records(screener, case.pk)) == size
        counts.append(len(queries))
    assert counts[0] == counts[1]


@pytest.mark.django_db(transaction=True)
def test_a_waiting_entry_rechecks_the_patient_after_a_move(
    cyto_case, screener, supervisor, patient, female
):
    other = create_patient(actor=supervisor, sex=female, family_name="Synthetic-Elsewhere")
    save = partial(record_part, **form(screener, cyto_case), volume="0.20")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            # A move holds the old patient before it takes the case. The writer must
            # wait here, while the case is still free for the move.
            type(patient).objects.select_for_update().only("pk").get(pk=patient.pk)
            pid, waiting = submit(pool, save)
            wait_for_block(pid, backend_pid(), waiting)
            move_case(
                actor=supervisor, case_id=cyto_case.pk, to_patient=other.pk, reason="Correct link."
            )
        with pytest.raises(ValidationError) as stale:
            waiting.result(timeout=WAIT)
    assert stale.value.code == "stale"
    assert not PartRecord.objects.exists() and not events().exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first", ["role", "entry", "cancel", "source"])
def test_waiting_entries_recheck_current_evidence(
    first, screener, cyto_case, cyto_parts, accessioner
):
    data = form(screener, cyto_case)
    save = partial(record_part, **data, volume="3")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if first == "role":
                close_access([screener.pk])
                screener.groups.clear()
            elif first == "cancel":
                cancel(accessioner, cyto_case)
            elif first == "source":
                correct_part(accessioner, cyto_case, cyto_parts[0], site_text="Another source")
            else:
                record_part(**data, volume="2")
            pid, waiting = submit(pool, save)
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(PermissionDenied if first == "role" else ValidationError):
            waiting.result(timeout=WAIT)
    assert PartRecord.objects.count() == events().count() == int(first == "entry")
