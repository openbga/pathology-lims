"""Signatures racing other changes, on independent PostgreSQL connections with the real services.
No race ends in a deadlock or a lock timeout; whoever comes second reads what the first committed;
a case is signed once, only by the pathologist it is assigned to when the signature commits, who
holds the Pathologist role and Can sign out cases then, and only the content its signer read.
Rendering needs WeasyPrint's libraries (the `renderer` fixture). Synthetic data only."""

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, connections, transaction

from accounts.models import User
from accounts.roles import SIGN_OUT_CAPABILITY
from cases.status import status_of
from cases.tests.conftest import PASSWORD
from core.models import AuditEvent, SignOff
from histology.checking import reject_slide
from histology.models import Slide
from patients.services import update_patient
from reports import rules, services
from reports.models import ReportVersion
from reports.selectors import preview_content
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import grant_sign_out, part_ids, signed_in
from signout.diagnosis import save_diagnosis
from signout.models import Diagnosis
from signout.services import assign_case

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("renderer")]

WAIT = 30


def fresh(user):
    """The account as the thread's own connection reads it."""
    return User.objects.get(pk=user.pk)


def seen_of(user, case):
    return preview_content(fresh(user), case.pk).seen


def signing(user, case, seen):
    def job():
        actor = fresh(user)
        with signed_in(actor):
            return services.sign_out(actor=actor, case_id=case.pk, password=PASSWORD, seen=seen)

    return job


def reassigning(supervisor, case, pathologist):
    def job():
        current = case.assignments.get(replaced_by__isnull=True)
        return assign_case(
            actor=fresh(supervisor),
            case_id=case.pk,
            pathologist=pathologist.pk,
            seen=current.pk,
            reason="Leave.",
        )

    return job


def changing(user, case, text):
    def job():
        draft = Diagnosis.objects.filter(case=case).order_by("pk").first()
        return save_diagnosis(
            actor=fresh(user),
            case_id=case.pk,
            parts=[part_ids(case)[0]],
            text=text,
            diagnosis_id=draft.pk,
            expected_revision=draft.revision,
        )

    return job


def rejecting(user, case, slide):
    def job():
        current = Slide.objects.get(pk=slide.pk)
        return reject_slide(
            actor=fresh(user),
            case_id=case.pk,
            slide_id=slide.pk,
            expected_revision=current.revision,
            reason="Folded section.",
            to_cut_again=True,
        )

    return job


def race(jobs, delays=None):
    """Run the jobs together; ('ok', value) or ('refused', error) for each. A database error (a
    deadlock, a lock timeout) fails the test."""
    start = Barrier(len(jobs))
    delays = delays or [0] * len(jobs)

    def run(job, delay):
        try:
            start.wait(timeout=WAIT)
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
                results.append(future.result(timeout=WAIT * 3))
            except OperationalError as exc:
                pytest.fail(f"database error: {exc}")
    return results


def words(result):
    kind, value = result
    return " ".join(getattr(value, "messages", [str(value)])) if kind == "refused" else ""


def signed_once_by(user):
    version = ReportVersion.objects.get()
    assert version.signed_by_id == user.pk
    assert SignOff.objects.count() == 1
    assert AuditEvent.objects.filter(action="report.signed_out").count() == 1
    return version


def nothing_signed_yet():
    assert not ReportVersion.objects.exists() and not SignOff.objects.exists()
    assert not AuditEvent.objects.filter(action="report.signed_out").exists()


@pytest.fixture
def held_render(monkeypatch):
    """Hold a signature in the middle of its transaction, after every lock and check, while it
    renders: (rendering, release) events."""
    rendering, release = Event(), Event()
    real = services.render_pdf

    def held(content):
        rendering.set()
        assert release.wait(timeout=WAIT)
        return real(content)

    monkeypatch.setattr(services, "render_pdf", held)
    return rendering, release


def in_thread(workers, job):
    def run():
        try:
            return job()
        except (ValidationError, PermissionDenied) as exc:
            return exc
        finally:
            connections.close_all()

    return workers.submit(run)


# --- Two signatures -----------------------------------------------------------------------------


@pytest.mark.parametrize("attempt", range(3))
def test_two_signatures_of_one_case_one_signs(attempt, signer, drafted):
    seen = seen_of(signer, drafted)
    results = race([signing(signer, drafted, seen), signing(signer, drafted, seen)])
    assert sorted(kind for kind, _ in results) == ["ok", "refused"]
    version = signed_once_by(signer)
    refusal = next(result for result in results if result[0] == "refused")
    assert f"its report is {version.number}" in words(refusal)


@pytest.mark.parametrize("attempt", range(2))
def test_the_pathologist_and_a_colleague_at_once(attempt, signer, drafted, make_user):
    colleague = grant_sign_out(make_user(f"colleague-{attempt}", "pathologist"))
    seen = seen_of(signer, drafted)
    results = race([signing(signer, drafted, seen), signing(colleague, drafted, seen)])
    assert results[0][0] == "ok"
    assert results[1][0] == "refused"
    assert "assigned to signer" in words(results[1]) or "its report is" in words(results[1])
    signed_once_by(signer)


# --- Signing while the case is reassigned -------------------------------------------------------


@pytest.mark.parametrize("attempt", range(3))
@pytest.mark.parametrize("late", ["sign", "reassign", "neither"])
def test_signing_racing_a_reassignment(attempt, late, signer, supervisor, drafted, make_user):
    other = make_user(f"patho-r-{late}-{attempt}", "pathologist")
    seen = seen_of(signer, drafted)
    delays = {"sign": [0.05, 0], "reassign": [0, 0.05], "neither": [0, 0]}[late]
    sign_result, assign_result = race(
        [signing(signer, drafted, seen), reassigning(supervisor, drafted, other)], delays
    )
    kinds = (sign_result[0], assign_result[0])
    assert kinds in {("ok", "refused"), ("refused", "ok")}, kinds
    if sign_result[0] == "ok":
        signed_once_by(signer)
        assert "past review" in words(assign_result)
        assert drafted.assignments.count() == 1
    else:
        nothing_signed_yet()
        assert "assigned to" in words(sign_result)
        assert drafted.assignments.get(replaced_by__isnull=True).pathologist_id == other.pk


def test_a_reassignment_waits_for_a_signature_under_way(
    signer, supervisor, drafted, make_user, held_render
):
    other = make_user("patho-wait", "pathologist")
    rendering, release = held_render
    seen = seen_of(signer, drafted)
    with ThreadPoolExecutor(max_workers=2) as workers:
        signature = in_thread(workers, signing(signer, drafted, seen))
        assert rendering.wait(timeout=WAIT)
        reassignment = in_thread(workers, reassigning(supervisor, drafted, other))
        time.sleep(1.5)
        assert not reassignment.done(), "the reassignment did not wait for the signature"
        release.set()
        signed = signature.result(timeout=WAIT)
        refused = reassignment.result(timeout=WAIT)
    assert signed.number.endswith("-R1")
    assert isinstance(refused, ValidationError) and "past review" in " ".join(refused.messages)
    signed_once_by(signer)


# --- Signing while the role or the capability is removed ----------------------------------------


def removing(user, what):
    def job():
        with transaction.atomic():
            account = fresh(user)
            if what == "role":
                account.groups.remove(Group.objects.get(name="pathologist"))
            else:
                account.user_permissions.remove(
                    Permission.objects.get(
                        codename=SIGN_OUT_CAPABILITY, content_type__app_label="accounts"
                    )
                )
        return time.monotonic()

    return job


@pytest.mark.parametrize("what", ["role", "capability"])
def test_a_removal_waits_for_a_signature_under_way(what, signer, drafted, held_render):
    rendering, release = held_render
    seen = seen_of(signer, drafted)
    with ThreadPoolExecutor(max_workers=2) as workers:
        signature = in_thread(workers, signing(signer, drafted, seen))
        assert rendering.wait(timeout=WAIT)
        removal = in_thread(workers, removing(signer, what))
        time.sleep(1.5)
        assert not removal.done(), f"the {what} removal did not wait for the signature"
        release.set()
        signed = signature.result(timeout=WAIT)
        removal.result(timeout=WAIT)
    assert signed.signed_by_pk == signer.pk
    signed_once_by(signer)


@pytest.mark.parametrize("what", ["role", "capability"])
def test_a_signature_after_a_removal_is_refused(what, signer, drafted):
    seen = seen_of(signer, drafted)
    removed, release = Event(), Event()

    def held_removal():
        try:
            with transaction.atomic():
                removing_now = removing(signer, what)
                removing_now()
                removed.set()
                assert release.wait(timeout=WAIT)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        removal = workers.submit(held_removal)
        assert removed.wait(timeout=WAIT)
        signature = in_thread(workers, signing(signer, drafted, seen))
        time.sleep(1.5)
        assert not signature.done(), "the signature did not wait for the removal"
        release.set()
        removal.result(timeout=WAIT)
        refused = signature.result(timeout=WAIT)
    assert isinstance(refused, PermissionDenied)
    expected = rules.NOT_ALLOWED if what == "role" else rules.NO_CAPABILITY
    assert str(refused) == expected
    nothing_signed_yet()


# --- Signing while a draft changes or a slide is rejected ---------------------------------------


@pytest.mark.parametrize("attempt", range(3))
@pytest.mark.parametrize("late", ["sign", "change", "neither"])
def test_signing_racing_a_draft_change(attempt, late, signer, drafted):
    seen = seen_of(signer, drafted)
    delays = {"sign": [0.05, 0], "change": [0, 0.05], "neither": [0, 0]}[late]
    sign_result, change_result = race(
        [signing(signer, drafted, seen), changing(signer, drafted, "Dysplastic nevus.")], delays
    )
    kinds = (sign_result[0], change_result[0])
    assert kinds in {("ok", "refused"), ("refused", "ok")}, kinds
    if sign_result[0] == "ok":
        version = signed_once_by(signer)
        assert "past review" in words(change_result)
        assert (
            "Compound melanocytic nevus."
            in ReportVersion.objects.with_content().get(pk=version.pk).content
        )
    else:
        nothing_signed_yet()
        assert "changed since you opened it" in words(sign_result)


def test_a_signature_waiting_for_a_draft_change_signs_nothing_it_did_not_read(signer, drafted):
    seen = seen_of(signer, drafted)
    saved, release = Event(), Event()

    def held_change():
        try:
            with transaction.atomic():
                changing(signer, drafted, "Dysplastic nevus.")()
                saved.set()
                assert release.wait(timeout=WAIT)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        change = workers.submit(held_change)
        assert saved.wait(timeout=WAIT)
        signature = in_thread(workers, signing(signer, drafted, seen))
        time.sleep(1.5)
        assert not signature.done(), "the signature did not wait for the draft change"
        release.set()
        change.result(timeout=WAIT)
        refused = signature.result(timeout=WAIT)
    assert isinstance(refused, ValidationError)
    assert "changed since you opened it" in " ".join(refused.messages)
    nothing_signed_yet()


@pytest.mark.parametrize("attempt", range(3))
def test_signing_racing_a_slide_rejection(attempt, slide_case, signer, histotechnologist):
    """Whichever commits first, the other sees it under the case lock: each order's whole outcome
    (review round 2, SO16)."""
    case, slide = slide_case
    seen = seen_of(signer, case)
    sign_result, reject_result = race(
        [signing(signer, case, seen), rejecting(histotechnologist, case, slide)]
    )
    assert {sign_result[0], reject_result[0]} == {"ok", "refused"}, (sign_result, reject_result)
    slide.refresh_from_db()
    if sign_result[0] == "ok":
        # Signed first: one report; the rejection, waiting for it, then read the case closed.
        signed_once_by(signer)
        assert status_of(histotechnologist, case) == "signed_out"
        assert reject_result[1].code == "closed"
        assert slide.rejected_at is None and not slide.to_cut_again
    else:
        # Rejected first: the slide is back on the bench, and the signature read the case in
        # histology: nothing signed.
        assert reject_result[0] == "ok" and reject_result[1].pk == slide.pk
        assert slide.rejected_at is not None and slide.to_cut_again
        nothing_signed_yet()
        assert status_of(histotechnologist, case) == "in_histology"
        assert "In histology" in words(sign_result)


def test_a_rejection_waits_for_a_signature_under_way(
    slide_case, signer, histotechnologist, held_render
):
    case, slide = slide_case
    rendering, release = held_render
    seen = seen_of(signer, case)
    with ThreadPoolExecutor(max_workers=2) as workers:
        signature = in_thread(workers, signing(signer, case, seen))
        assert rendering.wait(timeout=WAIT)
        rejection = in_thread(workers, rejecting(histotechnologist, case, slide))
        time.sleep(1.5)
        assert not rejection.done(), "the rejection did not wait for the signature"
        release.set()
        signature.result(timeout=WAIT)
        refused = rejection.result(timeout=WAIT)
    # It read the case under its lock once the signature committed: closed, so it takes no work
    # (review round 1, SO04).
    assert isinstance(refused, ValidationError) and refused.code == "closed"
    assert Slide.objects.get(pk=slide.pk).rejected_at is None


def test_a_patient_correction_waits_for_a_signature_under_way(
    signer, supervisor, drafted, held_render
):
    rendering, release = held_render
    seen = seen_of(signer, drafted)
    patient = drafted.patient

    def correcting():
        return update_patient(
            actor=fresh(supervisor),
            patient_id=patient.pk,
            expected_revision=patient.revision,
            reason="Spelling.",
            family_name="Zzcorrectedlater",
        )

    with ThreadPoolExecutor(max_workers=2) as workers:
        signature = in_thread(workers, signing(signer, drafted, seen))
        assert rendering.wait(timeout=WAIT)
        correction = in_thread(workers, correcting)
        time.sleep(1.5)
        assert not correction.done(), "the correction did not wait for the signature"
        release.set()
        signature.result(timeout=WAIT)
        correction.result(timeout=WAIT)
    content = ReportVersion.objects.with_content().get().content
    assert "Zzcasefamily" in content and "Zzcorrectedlater" not in content


# --- A stress run of ordinary operations --------------------------------------------------------


@pytest.mark.parametrize("run_number", range(3))
def test_a_stress_run_has_no_deadlock(
    run_number,
    signer,
    supervisor,
    assistant,
    make_user,
    accessioner,
    accession_args,
    punch,
    formalin,
    lab,
):
    from signout.tests.helpers import ready_cases

    colleague = grant_sign_out(make_user(f"colleague-stress-{run_number}", "pathologist"))
    cases = ready_cases(
        4,
        grosser=assistant,
        accessioner=accessioner,
        accession_args=accession_args,
        punch=punch,
        formalin=formalin,
    )
    for case in cases:
        assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
        save_diagnosis(actor=signer, case_id=case.pk, parts=part_ids(case), text="Benign.")
    pathologists = [signer, colleague]
    errors = []

    def worker(seed):
        rng = random.Random(seed)

        def job():
            for step in range(8):
                case = rng.choice(cases)
                action = rng.choice(["sign", "sign", "change", "reassign", "preview"])
                current = case.assignments.get(replaced_by__isnull=True)
                holder = next(p for p in pathologists if p.pk == current.pathologist_id)
                try:
                    if action == "sign":
                        signing(holder, case, seen_of(holder, case))()
                    elif action == "change":
                        changing(holder, case, f"Change {seed}-{step}.")()
                    elif action == "reassign":
                        target = colleague if holder.pk == signer.pk else signer
                        assign_case(
                            actor=fresh(supervisor),
                            case_id=case.pk,
                            pathologist=target.pk,
                            seen=current.pk,
                            reason="Cover.",
                        )
                    else:
                        preview_content(fresh(holder), case.pk)
                except ValidationError, PermissionDenied:
                    pass
                except OperationalError as exc:
                    errors.append(str(exc))
                    return

        return job

    threads = [threading.Thread(target=_closing(worker(seed))) for seed in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=WAIT * 6)
    assert not errors, errors
    # Each case is signed at most once, by its pathologist when it was signed.
    for version in ReportVersion.objects.select_related("report"):
        assert ReportVersion.objects.filter(report=version.report).count() == 1
        assignment = version.report.case.assignments.get(replaced_by__isnull=True)
        assert assignment.pathologist_id == version.signed_by_id
    assert SignOff.objects.count() == ReportVersion.objects.count()


def _closing(job):
    def run():
        try:
            job()
        finally:
            connections.close_all()

    return run


# --- A draft written by any path waits for a signature, then is refused -------------------------


def raw_draft_write(case, what):
    """A change of the case's drafts that no service makes (migration 0003 refuses it once the
    case is signed out), in a transaction of its own."""
    from django.utils import timezone

    def job():
        now = timezone.now()
        first = Diagnosis.objects.filter(case=case).order_by("pk").first()
        with transaction.atomic():
            if what == "a draft changed":
                Diagnosis.objects.filter(pk=first.pk).update(
                    text="Changed by another path.", revision=first.revision + 1, updated_at=now
                )
            else:
                Diagnosis.objects.create(
                    case_id=case.pk,
                    text="Added by another path.",
                    created_at=now,
                    created_by_id=first.created_by_id,
                    updated_at=now,
                    updated_by_id=first.created_by_id,
                )

    return job


@pytest.mark.parametrize("what", ["a draft changed", "a draft added"])
def test_a_draft_written_by_another_path_waits_for_a_signature_and_is_refused(
    what, signer, drafted, held_render
):
    from django.db import IntegrityError

    rendering, release = held_render
    seen = seen_of(signer, drafted)
    before = list(Diagnosis.objects.filter(case=drafted).order_by("pk").values())
    with ThreadPoolExecutor(max_workers=2) as workers:
        signature = in_thread(workers, signing(signer, drafted, seen))
        assert rendering.wait(timeout=WAIT)
        write = in_thread(workers, raw_draft_write(drafted, what))
        time.sleep(1.5)
        assert not write.done(), f"{what} did not wait for the signature"
        release.set()
        signature.result(timeout=WAIT)
        with pytest.raises(IntegrityError, match="kept as they were signed"):
            write.result(timeout=WAIT)
    signed_once_by(signer)
    assert list(Diagnosis.objects.filter(case=drafted).order_by("pk").values()) == before
