"""Stain results concern each counted case once. A mismatch can read another case."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from access_review import activity, selectors, services
from access_review.models import Finding
from cases.tests.test_cancellation_and_files_take_turns import other_connection
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core.concurrency import one_reading
from core.models import AuditEvent
from custody import events
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from processing import services as processing
from processing.models import Attempt as ProcessingAttempt
from processing.tests.helpers import start as start_processing
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from stain_runs import services as runs
from stain_runs import views
from stain_runs.models import Attempt, Member, Result, Run
from stain_runs.tests.conftest import *  # noqa: F403 - synthetic cases and slides
from stain_runs.tests.helpers import abandon_args, close, scan, start
from stain_runs.tests.test_run_pages import initial
from stain_runs.tests.test_run_pages import url as run_url
from stations.models import Scan
from stations.services import SCANNED

from .test_activity import DEFAULT
from .test_merges import entries, event_key
from .test_pages import main, url
from .test_processing_activity import assert_notes
from .test_signing import form_for

pytestmark = pytest.mark.django_db
RESULT = "stain_runs.result"


def test_case_notes_use_the_original_reading_for_review_workspace_and_terminal_pages(
    client, supervisor, reader, roster, case, another_case, patient, other_patient, monkeypatch
):
    move(supervisor, another_case.pk, other_patient)
    owners = [(case, patient), (another_case, other_patient)]
    user = supervisor
    client.force_login(user)
    path = run_url("start")
    assert_notes(client.get(path), user)
    assert_notes(client.get(run_url("repeat")), user)
    assert_notes(client.get(reverse("lookup", args=["stain-run-slides"])), user)
    assert_notes(client.get(path, {"slide": roster[0].pk}), user, owners[0])
    fields = {"stainer": "Example", "slide_ids": [item.pk for item in roster]}
    assert_notes(client.post(path, fields | {"stainer": ""}), user, *owners)
    review = client.post(path, fields)
    assert_notes(review, user, *owners)
    form = initial(review)
    assert_notes(client.post(path, form | {"action": "edit"}), user, *owners)
    assert client.post(path, form | {"fluorescent": "no"}).status_code == 302
    pk = Run.objects.get().pk
    assert_notes(client.get(run_url("runs")), user)
    assert_notes(client.get(run_url("abandon", pk)), user, *owners)
    scan(user, pk, roster[0])
    end = run_url("end", pk)
    before = client.get(end)
    assert_notes(before, user, *owners)
    assert_notes(client.post(end, initial(before) | {"reaction": "missing"}), user, *owners)

    @contextmanager
    def move_after_reading():
        with one_reading():
            yield
        move(supervisor, case.pk, other_patient)

    address = run_url("workspace", pk)
    with monkeypatch.context() as patch:
        patch.setattr(views, "one_reading", move_after_reading)
        page = client.get(address)
    old = assert_notes(page, user, *owners)
    current = assert_notes(client.get(address), user, (case, other_patient), owners[1])
    report = entries(reader, source="read", person=user.pk, patient=other_patient.pk)
    assert current <= report.keys() and len(old & report.keys()) == 1
    assert not any(row["inferred"] for row in report.values())


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("workflow", ["stain_runs", "processing"])
def test_a_mismatch_is_observed_before_another_case_moves_during_the_uncommitted_scan(
    client,
    reader,
    supervisor,
    histotechnologist,
    case,
    another_case,
    patient,
    other_patient,
    roster,
    monkeypatch,
    workflow,
):
    slide, _, other = roster
    user = histotechnologist
    move(supervisor, another_case.pk, other_patient)
    if workflow == "processing":
        pk = start_processing(user, slide.block)
        action, model = processing.ATTEMPTED, ProcessingAttempt
        identifier = f"{another_case.number}-A1"
    else:
        pk = start(user, slide)
        action, model = runs.ATTEMPTED, Attempt
        identifier = f"{another_case.number}-A1-{other.number}"
    address = reverse(f"{workflow}:workspace", args=[pk])
    client.force_login(user)
    form = initial(client.get(address))
    record = events.scanned

    def move_before_custody_entry(**kwargs):
        assert Scan.objects.get().outcome == "mismatch"
        with ThreadPoolExecutor(max_workers=1) as worker:
            worker.submit(
                other_connection, lambda: move(supervisor, another_case.pk, patient)
            ).result(timeout=20)
        return record(**kwargs)

    monkeypatch.setattr(events, "scanned", move_before_custody_entry)
    response = client.post(address, form | {"identifier": identifier})
    assert b"Mismatch" in response.content and identifier.encode() in response.content
    reads = assert_notes(response, user, (case, patient), (another_case, other_patient))
    checked = Scan.objects.get()
    moved = AuditEvent.objects.filter(action="case.moved").latest("occurred_at")
    assert checked.scanned_at == checked.custody.occurred_at < moved.occurred_at
    assert moved.occurred_at < checked.custody.recorded_at
    expected = {event_key(action, model.objects.get()), event_key(SCANNED, checked)}
    resolved = {event_key(events.RECORDED, checked.custody)}
    for owner, selected, changes in (
        (patient, case, expected),
        (other_patient, another_case, resolved),
    ):
        report = entries(reader, person=user.pk, patient=owner.pk)
        shown = {
            key: row
            for key, row in report.items()
            if row["request_ref"] == response["X-Request-ID"]
        }
        assert {key for key in shown if key[0] == "change"} == changes
        assert len(shown.keys() & reads) == 1
        assert all(row["case_number"] == selected.number for row in shown.values())
        assert identifier not in str(shown) and owner.family_name not in str(shown)


def test_redraw_drops_an_inaccessible_mismatch_and_deduplicates_a_visible_roster_case(
    client, case, another_case, roster, supervisor, patient, other_patient, monkeypatch
):
    slide, _, other = roster
    client.force_login(supervisor)
    address = run_url("workspace", start(supervisor, slide))
    form = initial(client.get(address))
    identifier = f"{another_case.number}-A1-{other.number}"
    scope = views.case_records
    with monkeypatch.context() as patch:
        patch.setattr(views, "case_records", lambda actor: scope(actor).exclude(pk=another_case.pk))
        hidden = client.post(address, form | {"identifier": identifier})
    assert identifier.encode() not in hidden.content and b"no longer available" in hidden.content
    assert_notes(hidden, supervisor, (case, patient))
    unknown = client.post(address, initial(hidden) | {"identifier": "Synthetic unknown"})
    assert b"Synthetic unknown" not in unknown.content
    assert_notes(unknown, supervisor, (case, patient))

    both = run_url("workspace", start(supervisor, slide, other))
    form = initial(client.get(both))
    record = runs.scan

    def move_before_redraw(**kwargs):
        result = record(**kwargs)
        move(supervisor, another_case.pk, other_patient)
        return result

    monkeypatch.setattr(runs, "scan", move_before_redraw)
    shown = client.post(both, form | {"identifier": identifier})
    assert b"Mismatch" in shown.content
    assert_notes(shown, supervisor, (case, patient), (another_case, other_patient))


def test_scans_counts_and_terminal_results_follow_each_case_at_the_time_of_the_change(
    reader,
    supervisor,
    accessioner,
    case,
    another_case,
    patient,
    other_patient,
    duplicate,
    roster,
    reason,
):
    slide, direct, other = roster
    move(supervisor, another_case.pk, other_patient)
    pk = start(supervisor, *roster)
    scan(supervisor, pk, slide)
    prior = Attempt.objects.get()
    moved = move(supervisor, case.pk, duplicate)
    for item in (direct, other):
        scan(supervisor, pk, item)
    close(supervisor, pk)
    result = Result.objects.get(run_id=pk)
    merge(supervisor, patient, duplicate)
    repeat = start(supervisor, *roster)
    for item in roster:
        scan(supervisor, repeat, item)
    issue = raised(accessioner, case, reason, slide.part)
    decided(accessioner, issue, "reject", reviewed_material=True)
    runs.abandon(**abandon_args(supervisor, repeat))
    abandoned = Result.objects.get(run_id=repeat)
    tied = AuditEvent.objects.create(
        actor=supervisor,
        occurred_at=moved.recorded_at,
        object_type="stain_runs.attempt",
        object_id=str(prior.pk),
        action="stain_runs.synthetic",
        after={"case": another_case.pk, "patient": other_patient.pk, "note": "Private example"},
    )
    ambiguous = entries(reader, record_type="stain_runs.attempt")[("change", str(tied.pk))]
    assert ambiguous["case_id"] == case.pk and ambiguous["patient"] is None
    assert "Private example" not in str(ambiguous)
    for owner, selected, attempts, endings in (
        (
            patient,
            case,
            [prior, *Attempt.objects.filter(expected__case=case, expected__run_id=repeat)],
            [(runs.ABANDONED, abandoned)],
        ),
        (
            duplicate,
            case,
            Attempt.objects.filter(expected__slide=direct, expected__run_id=pk),
            [(runs.ENDED, result)],
        ),
        (
            other_patient,
            another_case,
            Attempt.objects.filter(expected__case=another_case),
            [(runs.ENDED, result), (runs.ABANDONED, abandoned)],
        ),
    ):
        expected = {
            "stain_runs.attempt": {event_key(runs.ATTEMPTED, item) for item in attempts},
            "stain_runs.member": {
                event_key(runs.COUNTED, Member.objects.get(attempt=item)) for item in attempts
            },
            RESULT: {event_key(action, obj, after__case=selected.pk) for action, obj in endings},
        }
        for record_type, keys in expected.items():
            report = entries(reader, record_type=record_type, patient=owner.pk)
            assert report.keys() == keys
            for row in report.values():
                assert row["case_number"] == selected.number and row["patient"]["pk"] == owner.pk
                assert row["inferred"] and row["person_id"] == supervisor.pk
                for private in (owner.family_name, result.control_reference, abandoned.reason):
                    assert private not in str(row)
    assert len(entries(reader, record_type=RESULT)) == 4


def test_a_terminal_event_cannot_assign_an_unscanned_case_or_multiply_a_result(
    reader, supervisor, roster, case, another_case, patient
):
    slide, direct, _ = roster
    empty = start(supervisor, slide)
    runs.abandon(**abandon_args(supervisor, empty))
    pk = start(supervisor, *roster)
    for item in (slide, direct):
        scan(supervisor, pk, item)
    close(supervisor, pk)
    result = Result.objects.get(run_id=pk)
    counted = event_key(runs.ENDED, result, after__case=case.pk)
    for action, key in (
        (runs.ENDED, another_case.pk),
        (runs.ENDED, str(case.pk)),
        (runs.ENDED, 2**63),
        (runs.ABANDONED, case.pk),
    ):
        AuditEvent.objects.create(
            actor=supervisor,
            object_type=RESULT,
            object_id=str(result.pk),
            action=action,
            after={"case": key, "run": pk, "note": "Synthetic private note"},
        )
    assert entries(reader, record_type=RESULT, patient=patient.pk).keys() == {counted}
    terminal = entries(reader, record_type=RESULT)
    assert len(terminal) == 6
    assert terminal.pop(counted)["case_id"] == case.pk
    headers = entries(reader, record_type="stain_runs.run")
    assert len(headers) == 2
    for row in [*headers.values(), *terminal.values()]:
        assert row["case_id"] is None and row["patient"] is None
        assert "Synthetic private note" not in str(row)


@pytest.mark.confirmation
def test_stain_result_review_is_separate_from_bench_permissions_and_rechecks_moved_cases(
    client,
    supervisor,
    reader,
    roster,
    patient,
    other_patient,
    case,
    make_user,
    clinic,
    review_grant,
):
    pk = start(supervisor, roster[0])
    scan(supervisor, pk, roster[0])
    close(supervisor, pk)
    portal = make_user("portal-stain-review", "supervisor", client=clinic)
    portal.user_permissions.add(review_grant)
    for denied in (portal, supervisor):
        with pytest.raises(PermissionDenied):
            activity.count(denied, DEFAULT | {"record_type": RESULT})
        client.force_login(denied)
        assert client.get(url("workspace"), {"record_type": RESULT}).status_code == 403
    client.force_login(reader)
    assert client.get(run_url("workspace", pk)).status_code == 403
    path = url("patient", patient.pk) + "?record_type=" + RESULT
    address, stale, before = form_for(client, path)
    assert len(before["rows"]) == 1 and not before["rows"][0]["inferred"]
    move(supervisor, case.pk, other_patient)
    assert services.STALE.encode() in main(client.post(address, stale))
    assert not Finding.objects.exists()
    address, valid, after = form_for(client, path)
    assert after["rows"][0]["inferred"]
    assert client.post(address, valid).status_code == 302
    assert selectors.signed_facts(reader, Finding.objects.get())["rows"] == after["rows"]
