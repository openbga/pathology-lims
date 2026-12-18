"""Case-scoped transcription and complete revisions of synthetic requisitions."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from functools import partial

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from accounts.acting import close_access
from accounts.models import User
from cases.tests.issued import move_case
from cases.tests.test_correction_services import cancel, correct_part
from catalog.models import CaseKind, CaseType
from catalog.services import create_reason
from core.models import AuditEvent
from cytology.gynecology import history_for_case, latest_preparations, record_history
from cytology.models import GynecologyHistory
from histology.tests.helpers import accession_case
from patients.services import create_patient
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from requisitions.tests.helpers import decided, raised

pytestmark = pytest.mark.django_db


@pytest.fixture
def gynecology_case(accessioner, accession_args):
    kind = CaseType.objects.create(
        code="LOCAL", name="Local gynecologic case", kind=CaseKind.GYN_CYTOLOGY, prefix="Z"
    )
    args = accession_args(case_type=kind)
    source = args["parts"][0]
    args["parts"] = [{**source, "site_text": site} for site in ("Source one", "Source two")]
    return accession_case(actor=accessioner, **args)


def events():
    return AuditEvent.objects.filter(object_type="cytology.gynecologyhistory")


def form(actor, case):
    record = history_for_case(actor, case.pk)
    return {
        "actor": actor,
        "case_id": case.pk,
        "evidence": record.evidence,
        "preparations": {
            part.part_id: part.preparation or "smear"
            for part in record.parts
            if not part.rejected or part.preparation
        },
    }


def test_case_history_keeps_each_reading_and_records_missing_answers(
    accessioner, gynecology_case, make_user, patient
):
    case = gynecology_case
    read = history_for_case(accessioner, case.pk)
    assert read.current is None and read.evidence
    assert [part.site_text for part in read.parts] == ["Source one", "Source two"]
    assert all(not part.fixed and not part.preparation for part in read.parts)
    assert latest_preparations(case.pk) == (None, {})
    a, b = read.parts
    methods = {a.part_id: "smear", b.part_id: "liquid_based"}
    answers = {
        "last_menstrual_period": "Approximate month as supplied",
        "prior_abnormal_reports": "No",
        "treatment": "",
        "biopsy": "Unknown",
        "adjunct_tests": "Local request\nSecond request",
        "other_history": [{"label": "First", "value": "未確認"}, {"label": "Second", "value": ""}],
    }
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    initial = record_history(**(form(accessioner, case) | {"preparations": methods}), **answers)
    assert initial.previous is None and initial.number == 1 and not initial.reason
    assert initial.patient_id == patient.pk and initial.recorded_by == accessioner
    original = GynecologyHistory.objects.values().get()
    assert latest_preparations(case.pk) == (initial.pk, methods)

    admin = make_user("editor", "admin", first_name="First", last_name="Recorder")
    corrected = record_history(
        **form(admin, case), **(answers | {"treatment": "New answer"}), reason="Later response."
    )
    assert corrected.number == 2 and corrected.previous_id == initial.pk
    assert corrected.recorded_at >= initial.recorded_at
    assert GynecologyHistory.objects.values().get(pk=initial.pk) == original
    User.objects.filter(pk=admin.pk).update(first_name="Updated")
    shown = history_for_case(accessioner, case.pk)
    assert [row.pk for row in shown.history] == [corrected.pk, initial.pk]
    assert shown.current.recorder == "First Recorder"
    assert shown.current.preparations == methods
    assert shown.current.treatment == "New answer" and shown.history[1].treatment == ""
    assert shown.history[1].other_history == answers["other_history"]
    assert latest_preparations(case.pk) == (corrected.pk, methods)
    first, second = events().order_by("occurred_at")
    assert first.actor == accessioner and first.action == "cytology.gynecology_recorded"
    assert first.object_id == str(initial.pk)
    assert first.after == {
        "case": case.pk,
        "case_revision": case.revision,
        "number": 1,
        "previous": None,
        **answers,
        "preparations": {str(key): method for key, method in methods.items()},
    }
    assert second.actor == admin and second.action == "cytology.gynecology_corrected"
    assert second.object_id == str(corrected.pk) and second.reason == "Later response."
    assert second.before == {} and second.after["previous"] == initial.pk
    assert second.after["treatment"] == "New answer"
    for private in ("patient_id", patient.family_name, "container_label"):
        assert private not in repr(asdict(shown))
        assert private not in repr(list(events().values("before", "after", "reason")))


def test_fresh_staff_scope_for_history_and_accession_roles_for_writes(
    accessioner, gynecology_case, supervisor, screener, billing, make_user, clinic, other_clinic
):
    case = gynecology_case
    data = form(accessioner, case)
    original = record_history(**data)
    for reader in (screener, billing):
        read = history_for_case(reader, case.pk)
        assert read.current.pk == original.pk and not read.evidence
        with pytest.raises(PermissionDenied):
            record_history(**(data | {"actor": reader}))
    stale = User.objects.get(pk=accessioner.pk)
    accessioner.groups.clear()
    for denied in (
        stale,
        make_user("portal", client=clinic),
        make_user("elsewhere", client=other_clinic),
        make_user("operator", is_superuser=True, is_staff=True),
        make_user("inactive", "client_services", is_active=False),
        AnonymousUser(),
    ):
        with pytest.raises(PermissionDenied):
            history_for_case(denied, case.pk)
        with pytest.raises(PermissionDenied):
            record_history(**(data | {"actor": denied}))
    assert record_history(**form(supervisor, case), biopsy="Unclear", reason="Updated.").number == 2
    assert events().count() == 2


def test_history_never_crosses_routes_accounts_or_part_sets(
    accessioner, supervisor, gynecology_case, cyto_case, accession_args
):
    ordinary = accession_case(actor=accessioner, **accession_args())
    data = form(accessioner, gynecology_case)
    for case in (ordinary, cyto_case):
        assert history_for_case(accessioner, case.pk) is None
        with pytest.raises(ValidationError):
            record_history(**(data | {"case_id": case.pk}))
    other_part = ordinary.parts.get()
    methods = data["preparations"]
    first = next(iter(methods))
    for changes in (
        {"case_id": True},
        {"actor": supervisor},
        {"case_id": 2**63},
        {"evidence": None},
        {"evidence": "0" * 64},
        {"evidence": "\ud800" * 64},
        {"preparations": None},
        {"preparations": {first: "smear"}},
        {"preparations": {**methods, other_part.pk: "smear"}},
        {"preparations": {**methods, first: "cytospin"}},
        {"preparations": {**methods, first: []}},
        {"preparations": {**methods, True: "smear"}},
        {"last_menstrual_period": 42},
        {"biopsy": "A" * 2001},
        {"treatment": "\x00"},
        {"adjunct_tests": "\ud800"},
        {"prior_abnormal_reports": None},
        {"other_history": "answer"},
        {"other_history": [{"label": "  ", "value": "answer"}]},
        {"other_history": [{"label": "extra"}]},
        {"other_history": [{"label": "x", "value": "x", "extra": "x"}]},
        {"other_history": [{"label": "x" * 121, "value": ""}]},
        {"other_history": [{"label": "x", "value": "y" * 2001}]},
        {"other_history": [{"label": "x", "value": ""}] * 51},
        {"reason": "No earlier entry."},
    ):
        with pytest.raises(ValidationError):
            record_history(**(data | changes))
    assert not events().exists() and not GynecologyHistory.objects.exists()


def test_correction_requires_an_actual_change_reason_and_current_reading(
    accessioner, gynecology_case
):
    case = gynecology_case
    old = form(accessioner, case)
    first = record_history(**old)
    with pytest.raises(ValidationError) as stale:
        record_history(**old, treatment="Another answer", reason="Correction.")
    assert stale.value.code == "stale"
    fresh = form(accessioner, case)
    with pytest.raises(ValidationError) as same:
        record_history(**fresh, reason="No change.")
    assert same.value.code == "unchanged"
    for reason in ("", "  ", "x" * 1001):
        with pytest.raises(ValidationError) as refusal:
            record_history(**fresh, treatment="Another answer", reason=reason)
        assert "reason" in refusal.value.message_dict
    part = case.parts.first()
    correct_part(accessioner, case, part, site_text="Updated source")
    with pytest.raises(ValidationError) as stale:
        record_history(**fresh, treatment="Another answer", reason="Correction.")
    assert stale.value.code == "stale"
    read = history_for_case(accessioner, case.pk)
    assert read.parts[0].site_text == "Updated source" and read.current.pk == first.pk
    data = form(accessioner, case)
    data["preparations"][part.pk] = "liquid_based"
    correction = record_history(**data, reason="Correct the preparation.")
    assert correction.previous_id == first.pk
    assert latest_preparations(case.pk)[1][part.pk] == "liquid_based"


def test_hold_allows_transcription_but_rejection_freezes_method_and_closure_ends_writes(
    accessioner, gynecology_case, supervisor
):
    case = gynecology_case
    part = case.parts.first()
    old = form(accessioner, case)
    reason = create_reason(actor=supervisor, code="REQUEST", name="Review requested")
    issue = raised(accessioner, case, reason, part)
    with pytest.raises(ValidationError) as stale:
        record_history(**old)
    assert stale.value.code == "stale"
    first = record_history(**form(accessioner, case))
    decided(accessioner, issue, "reject", reviewed_material=True)
    source = history_for_case(accessioner, case.pk).parts[0]
    assert source.fixed and source.rejected and source.preparation == "smear"
    data = form(accessioner, case)
    for new in ("liquid_based", None):
        methods = data["preparations"].copy()
        if new:
            methods[part.pk] = new
        else:
            del methods[part.pk]
        with pytest.raises(ValidationError, match="preparation"):
            record_history(**(data | {"preparations": methods}), reason="Other response.")
    corrected = record_history(**data, treatment="New response", reason="Replied.")
    assert corrected.previous_id == first.pk
    latest = form(accessioner, case)
    cancel(accessioner, case)
    with pytest.raises(ValidationError) as closed:
        record_history(**latest, reason="Later.")
    assert closed.value.code == "closed"
    read = history_for_case(accessioner, case.pk)
    assert not read.evidence and read.current.pk == corrected.pk and len(read.history) == 2


def test_rejection_before_any_history_does_not_invent_a_preparation(
    accessioner, gynecology_case, supervisor
):
    case = gynecology_case
    part = case.parts.first()
    reason = create_reason(actor=supervisor, code="REQUEST", name="Review requested")
    issue = raised(accessioner, case, reason, part)
    decided(accessioner, issue, "reject", reviewed_material=True)
    data = form(accessioner, case)
    with pytest.raises(ValidationError):
        record_history(**(data | {"preparations": data["preparations"] | {part.pk: "smear"}}))
    saved = record_history(**data)
    assert str(part.pk) not in saved.preparations


def test_history_stays_with_recording_patient_when_case_moves(
    accessioner, gynecology_case, supervisor, patient, female, billing
):
    case = gynecology_case
    first = record_history(**form(accessioner, case))
    old = form(accessioner, case)
    other = create_patient(actor=supervisor, sex=female, family_name="Synthetic-Other")
    for destination in (other.pk, patient.pk, other.pk):
        move_case(actor=supervisor, case_id=case.pk, to_patient=destination, reason="Correct link.")
        with pytest.raises(ValidationError) as stale:
            record_history(**old, reason="Already moved.", biopsy="New wording")
        assert stale.value.code == "stale"
    reads = []

    def track(execute, sql, params, many, context):
        if "patients_patient" in sql:
            reads.append((sql, params))
        return execute(sql, params, many, context)

    with connection.execute_wrapper(track):
        correction = form(accessioner, case) | {"reason": "New answer.", "biopsy": "No"}
        with pytest.raises(PermissionDenied):
            record_history(**(correction | {"actor": billing}))
        assert not reads
        second = record_history(**correction)
    assert len(reads) == 1
    sql, params = reads[0]
    assert sql.startswith('SELECT "id" FROM "patients_patient" WHERE "id" = ANY(%s)')
    assert sql.endswith("FOR SHARE") and params == [[other.pk]]
    first.refresh_from_db()
    assert first.patient_id == patient.pk and second.patient_id == other.pk
    assert second.case_revision > first.case_revision and second.previous_id == first.pk
    assert events().count() == 2


def test_reading_history_does_not_query_per_part_or_revision(
    accessioner, accession_args, gynecology_case
):
    counts = []
    for size in (1, 40):
        part = accession_args()["parts"][0]
        args = accession_args(case_type=gynecology_case.case_type, parts=[part] * size)
        case = accession_case(actor=accessioner, **args)
        record_history(**form(accessioner, case))
        if size > 1:
            record_history(**form(accessioner, case), reason="Added answer.", treatment="No")
        with CaptureQueriesContext(connection) as queries:
            assert len(history_for_case(accessioner, case.pk).parts) == size
        counts.append(len(queries))
    assert counts[0] == counts[1]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first", ["role", "correction", "move", "cancel"])
def test_waiting_correction_rechecks_the_committed_record(
    first, accessioner, supervisor, gynecology_case, patient, female
):
    case = gynecology_case
    original = record_history(**form(accessioner, case))
    data = form(accessioner, case)
    save = partial(record_history, **data, treatment="Later", reason="Another response.")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if first == "role":
                close_access([accessioner.pk])
                accessioner.groups.clear()
            elif first == "cancel":
                cancel(supervisor, case)
            elif first == "correction":
                record_history(**data, treatment="First", reason="First response.")
            else:
                other = create_patient(actor=supervisor, sex=female, family_name="Other")
                type(patient).objects.select_for_update().only("pk").get(pk=patient.pk)
            pid, waiting = submit(pool, save)
            wait_for_block(pid, backend_pid(), waiting)
            if first == "move":
                move_case(
                    actor=supervisor, case_id=case.pk, to_patient=other.pk, reason="Correct link."
                )
        with pytest.raises(PermissionDenied if first == "role" else ValidationError):
            waiting.result(timeout=WAIT)
    assert events().count() == GynecologyHistory.objects.count() == 1 + int(first == "correction")
    assert not GynecologyHistory.objects.filter(treatment="Later").exists()
    assert original.number == 1
