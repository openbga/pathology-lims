"""Competing diagnosis changes use independent PostgreSQL connections and the real services. No
race may end in a deadlock or a lock timeout; whoever comes second finds what the first saved, and
a draft is never written by someone who is not the case's pathologist when it commits. Synthetic
data only."""

import random
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, connections
from django.db.models import Count

from accounts.models import User
from core.models import AuditEvent
from signout.diagnosis import remove_diagnosis, save_diagnosis
from signout.models import Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.selectors import pathologist_label
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403
from signout.tests.diagnosis_helpers import *  # noqa: F403
from signout.tests.diagnosis_helpers import draft, events
from signout.tests.helpers import ready_cases

pytestmark = pytest.mark.django_db(transaction=True)


def fresh(user):
    """The account as the thread's own connection reads it."""
    return User.objects.get(pk=user.pk)


def race(jobs, delays=None):
    """Run each job together; return ('ok', value) or ('refused', error) for each, failing on any
    database error (a deadlock or lock timeout)."""
    start = Barrier(len(jobs))
    delays = delays or [0] * len(jobs)

    def run(job, delay):
        try:
            start.wait(timeout=10)
            time.sleep(delay)
            try:
                return "ok", job()
            except (ValidationError, PermissionDenied) as exc:
                return "refused", exc
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(jobs)) as workers:
        futures = [workers.submit(run, job, delay) for job, delay in zip(jobs, delays, strict=True)]
        results = []
        for future in futures:
            try:
                results.append(future.result(timeout=90))
            except OperationalError as exc:
                pytest.fail(f"database error: {exc}")
    return results


def kinds(results):
    return [kind for kind, _ in results]


def message_of(results):
    return " ".join(
        " ".join(getattr(value, "messages", [str(value)]))
        for kind, value in results
        if kind == "refused"
    )


def saver(actor, case, parts, text, **kwargs):
    def job():
        return save_diagnosis(actor=fresh(actor), case_id=case.pk, parts=parts, text=text, **kwargs)

    return job


def remover(actor, made, revision):
    def job():
        return remove_diagnosis(
            actor=fresh(actor),
            case_id=made.case_id,
            diagnosis_id=made.pk,
            expected_revision=revision,
        )

    return job


def reassigner(actor, case, pathologist):
    def job():
        current = case.assignments.get(replaced_by__isnull=True)
        return assign_case(
            actor=fresh(actor),
            case_id=case.pk,
            pathologist=pathologist.pk,
            seen=current.pk,
            reason="Leave.",
        )

    return job


# --- Two changes of one draft -------------------------------------------------------------------


@pytest.mark.parametrize("attempt", range(3))
def test_two_saves_of_one_draft_with_the_same_revision_one_wins(attempt, pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]], "First.")
    results = race(
        [
            saver(
                pathologist, mine, [ids[0]], "Writer one", diagnosis_id=made.pk, expected_revision=1
            ),
            saver(
                pathologist, mine, [ids[0]], "Writer two", diagnosis_id=made.pk, expected_revision=1
            ),
        ]
    )
    assert sorted(kinds(results)) == ["ok", "refused"]
    assert "revision 2" in message_of(results)
    won = next(value for kind, value in results if kind == "ok")
    saved = Diagnosis.objects.get()
    assert saved.revision == 2 and saved.text == won.text
    assert DiagnosisRevision.objects.filter(diagnosis=saved).count() == 2
    assert events("diagnosis.changed").count() == 1


@pytest.mark.parametrize("attempt", range(3))
def test_a_change_and_a_removal_with_the_same_revision_one_wins(attempt, pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]], "First.")
    results = race(
        [
            saver(
                pathologist, mine, [ids[0]], "Changed", diagnosis_id=made.pk, expected_revision=1
            ),
            remover(pathologist, made, 1),
        ]
    )
    assert sorted(kinds(results)) == ["ok", "refused"]
    saved = Diagnosis.objects.get()
    assert saved.revision == 2
    assert DiagnosisRevision.objects.filter(diagnosis=saved).count() == 2
    in_force = DiagnosisPart.objects.filter(diagnosis=saved, released_at__isnull=True).count()
    assert in_force == (0 if saved.removed_at else 1)


@pytest.mark.parametrize("attempt", range(3))
def test_two_drafts_for_one_part_at_once_one_wins(attempt, pathologist, mine, ids):
    results = race(
        [
            saver(pathologist, mine, [ids[0]], "One"),
            saver(pathologist, mine, [ids[0], ids[1]], "Two"),
        ]
    )
    assert sorted(kinds(results)) == ["ok", "refused"]
    assert "is covered by another diagnosis" in message_of(results)
    assert Diagnosis.objects.count() == 1
    assert DiagnosisPart.objects.filter(part_id=ids[0], released_at__isnull=True).count() == 1


# --- A save racing a reassignment ---------------------------------------------------------------


@pytest.mark.parametrize("attempt", range(4))
@pytest.mark.parametrize("late", ["save", "reassign", "neither"])
def test_a_save_racing_a_reassignment(
    attempt, late, supervisor, pathologist, pathologist_two, mine, ids
):
    delays = {"save": [0.03, 0], "reassign": [0, 0.03], "neither": [0, 0]}[late]
    results = race(
        [
            saver(pathologist, mine, [ids[0]], "Raced draft"),
            reassigner(supervisor, mine, pathologist_two),
        ],
        delays,
    )
    save_kind, save_value = results[0]
    assign_kind, _ = results[1]
    # The reassignment never depends on the draft: it always proceeds.
    assert assign_kind == "ok"
    assert mine.assignments.get(replaced_by__isnull=True).pathologist_id == pathologist_two.pk
    if save_kind == "ok":
        # Saved before the reassignment took the case: by the pathologist who had it then.
        saved = Diagnosis.objects.get()
        assert saved.created_by_id == pathologist.pk and saved.pk == save_value.pk
        assert events("diagnosis.drafted").count() == 1
    else:
        assert pathologist_label(pathologist_two) in message_of(results)
        assert not Diagnosis.objects.exists() and not events().exists()
    # Never a draft written by someone who is not the pathologist at commit.
    for row in Diagnosis.objects.all():
        assert row.created_by_id in {pathologist.pk}


@pytest.mark.parametrize("attempt", range(3))
def test_a_change_racing_a_reassignment_is_by_the_pathologist_of_its_commit(
    attempt, supervisor, pathologist, pathologist_two, mine, ids
):
    made = draft(pathologist, mine, [ids[0]], "First.")
    results = race(
        [
            saver(
                pathologist,
                mine,
                [ids[0]],
                "By the first",
                diagnosis_id=made.pk,
                expected_revision=1,
            ),
            reassigner(supervisor, mine, pathologist_two),
        ]
    )
    assert results[1][0] == "ok"
    saved = Diagnosis.objects.get()
    if results[0][0] == "ok":
        assert saved.text == "By the first" and saved.updated_by_id == pathologist.pk
    else:
        assert pathologist_label(pathologist_two) in message_of(results)
        assert saved.text == "First." and saved.revision == 1


@pytest.mark.parametrize("attempt", range(3))
def test_the_old_and_the_new_pathologist_save_at_once(
    attempt, supervisor, pathologist, pathologist_two, mine, ids
):
    """The new pathologist's save comes after the reassignment commits; the old one's is refused
    from then on."""
    current = mine.assignments.get(replaced_by__isnull=True)
    assign_case(
        actor=supervisor,
        case_id=mine.pk,
        pathologist=pathologist_two.pk,
        seen=current.pk,
        reason="Leave.",
    )
    results = race(
        [
            saver(pathologist, mine, [ids[0]], "Old one"),
            saver(pathologist_two, mine, [ids[1]], "New one"),
        ]
    )
    assert kinds(results) == ["refused", "ok"]
    assert Diagnosis.objects.get().created_by_id == pathologist_two.pk


# --- A stress run of ordinary operations --------------------------------------------------------


@pytest.mark.parametrize("run_number", range(3))
def test_a_stress_run_has_no_deadlock(
    run_number,
    supervisor,
    assistant,
    pathologist,
    pathologist_two,
    accessioner,
    accession_args,
    punch,
    formalin,
):
    cases = ready_cases(
        3,
        grosser=assistant,
        accessioner=accessioner,
        accession_args=accession_args,
        punch=punch,
        formalin=formalin,
    )
    for case in cases:
        assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    part_ids = {case.pk: list(case.parts.values_list("pk", flat=True)) for case in cases}
    pathologists = [pathologist, pathologist_two]

    def worker(seed):
        rng = random.Random(seed)

        def job():
            outcome = {"ok": 0, "refused": 0}
            for step in range(10):
                case = rng.choice(cases)
                action = rng.choice(["draft", "draft", "change", "remove", "reassign"])
                try:
                    if action == "reassign":
                        current = case.assignments.get(replaced_by__isnull=True)
                        target = (
                            pathologist_two
                            if current.pathologist_id == pathologist.pk
                            else pathologist
                        )
                        assign_case(
                            actor=fresh(supervisor),
                            case_id=case.pk,
                            pathologist=target.pk,
                            seen=current.pk,
                            reason="Cover.",
                        )
                    else:
                        actor = fresh(rng.choice(pathologists))
                        rows = list(Diagnosis.objects.filter(case=case, removed_at__isnull=True))
                        row = rng.choice(rows) if rows else None
                        if action == "draft" or row is None:
                            save_diagnosis(
                                actor=actor,
                                case_id=case.pk,
                                parts=part_ids[case.pk],
                                text=f"Draft {seed}-{step}",
                            )
                        elif action == "change":
                            save_diagnosis(
                                actor=actor,
                                case_id=case.pk,
                                parts=part_ids[case.pk],
                                text=f"Change {seed}-{step}",
                                diagnosis_id=row.pk,
                                expected_revision=row.revision,
                            )
                        else:
                            remove_diagnosis(
                                actor=actor,
                                case_id=case.pk,
                                diagnosis_id=row.pk,
                                expected_revision=row.revision,
                            )
                    outcome["ok"] += 1
                except ValidationError, PermissionDenied:
                    outcome["refused"] += 1
            return outcome

        return job

    results = race([worker(run_number * 10 + n) for n in range(5)])
    assert all(kind == "ok" for kind in kinds(results))
    # What is left is whole: one link in force per part, each draft's revisions numbered 1..n,
    # one event per revision, and the removed draft holds no link.
    assert not (
        DiagnosisPart.objects.filter(released_at__isnull=True)
        .values("part_id")
        .annotate(n=Count("pk"))
        .filter(n__gt=1)
        .exists()
    )
    for row in Diagnosis.objects.all():
        numbers = list(
            DiagnosisRevision.objects.filter(diagnosis=row)
            .order_by("number")
            .values_list("number", flat=True)
        )
        assert numbers == list(range(1, row.revision + 1))
        assert (
            AuditEvent.objects.filter(
                object_type="signout.diagnosis", object_id=str(row.pk)
            ).count()
            == row.revision
        )
        if row.removed_at:
            assert not DiagnosisPart.objects.filter(
                diagnosis=row, released_at__isnull=True
            ).exists()
        else:
            assert DiagnosisPart.objects.filter(diagnosis=row, released_at__isnull=True).exists()
