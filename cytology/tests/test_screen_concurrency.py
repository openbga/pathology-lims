"""Real PostgreSQL lock waits, including invalidation after the original form was issued."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction

from cases.tests import issued
from core.models import AuditEvent
from cytology.models import Screening, ScreeningSlide
from cytology.screening import record_screening
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.tests.conftest import he as he
from histology.tests.test_staining_services import reject
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.services import assign_case

from .screen_helpers import checked_direct as checked_direct
from .screen_helpers import details, form, screen
from .test_screen_storage import direct_values

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("commit", [True, False])
def test_the_second_writer_sees_a_competing_screening_only_if_it_commits(
    commit, screener, cyto_case, checked_direct, make_user
):
    user, case = screener, cyto_case
    other = make_user("second-cytotechnologist", "cytotechnologist")
    first = form(user, case)
    second = partial(record_screening, **form(other, case))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            record_screening(**first)
            pid, waiting = submit(pool, second)
            wait_for_block(pid, backend_pid(), waiting)
            if not commit:
                transaction.set_rollback(True)
        if commit:
            with pytest.raises(ValidationError) as refused:
                waiting.result(timeout=WAIT)
            assert refused.value.code == "stale"
        else:
            assert waiting.result(timeout=WAIT).recorded_by_id == other.pk
    saved = Screening.objects.get()
    assert saved.recorded_by_id == (user.pk if commit else other.pk)
    assert ScreeningSlide.objects.get().screening_id == saved.pk
    event = AuditEvent.objects.get(object_type="cytology.screening")
    assert event.actor_id == saved.recorded_by_id


@pytest.mark.parametrize(
    "change", ["source", "details", "move", "assignment", "hold", "slide", "part", "close", "role"]
)
def test_recording_rechecks_work_and_authority_after_a_wait(
    change,
    screener,
    cyto_case,
    cyto_parts,
    checked_direct,
    supervisor,
    accessioner,
    histotechnologist,
    reason,
    other_patient,
    pathologist,
    make_user,
):
    user, case, part = screener, cyto_case, cyto_parts[0]
    issue = raised(accessioner, case, reason, part) if change == "part" else None
    if change == "assignment":
        original = assign_case(
            actor=supervisor, case_id=case.pk, pathologist=pathologist, seen=None
        )
        other = make_user("new-assignment", "pathologist")
    attempt = partial(record_screening, **form(user, case))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "source":
                issued.correct_part(
                    actor=accessioner,
                    case_id=case.pk,
                    part_id=part.pk,
                    site_text="Revised source.",
                    reason="Correction.",
                )
            elif change == "details":
                details(user, part, "Different observation.", "New details.")
            elif change == "move":
                move(supervisor, case.pk, other_patient)
            elif change == "assignment":
                next_assignment = assign_case(
                    actor=supervisor,
                    case_id=case.pk,
                    pathologist=other,
                    seen=original.pk,
                    reason="Coverage changed.",
                )
                assign_case(
                    actor=supervisor,
                    case_id=case.pk,
                    pathologist=pathologist,
                    seen=next_assignment.pk,
                    reason="Original reviewer returned.",
                )
            elif change == "hold":
                raised(accessioner, case, reason)
            elif change == "slide":
                reject(histotechnologist, case, checked_direct, to_cut_again=False)
            elif change == "part":
                decided(accessioner, issue, "reject", reviewed_material=True)
            elif change == "close":
                issued.cancel_case(actor=accessioner, case_id=case.pk, reason="Duplicate.")
            elif change == "role":
                user.groups.clear()
            pid, waiting = submit(pool, attempt)
            wait_for_block(pid, backend_pid(), waiting)
        if change == "role":
            with pytest.raises(PermissionDenied):
                waiting.result(timeout=WAIT)
        else:
            with pytest.raises(ValidationError) as refused:
                waiting.result(timeout=WAIT)
            assert refused.value.code == ("closed" if change == "close" else "stale")
    assert not Screening.objects.exists() and not ScreeningSlide.objects.exists()
    assert not AuditEvent.objects.filter(object_type="cytology.screening").exists()


def test_a_concurrent_void_and_notes_correction_cannot_fork_a_head(
    screener, cyto_case, checked_direct
):
    user, case = screener, cyto_case
    original = screen(user, case)
    correct = form(user, case, action="correct", notes="Later note.", reason="Corrected wording.")
    void = form(user, case, action="void", reason="Entry in error.")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            corrected = record_screening(**correct)
            pid, waiting = submit(pool, partial(record_screening, **void))
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(ValidationError) as refused:
            waiting.result(timeout=WAIT)
        assert refused.value.code == "stale"
    assert Screening.objects.get(previous=original) == corrected
    assert Screening.objects.get(successor__isnull=True) == corrected


@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_older_snapshots_are_refused_in_the_service_and_by_the_database(
    level, screener, cyto_case, checked_direct
):
    claim = form(screener, cyto_case)
    fields = direct_values(screener, cyto_case, checked_direct)
    for error, attempt in (
        (ValidationError, partial(record_screening, **claim)),
        (DatabaseError, partial(Screening.objects.create, **fields)),
    ):
        with (
            pytest.raises(error, match="READ COMMITTED"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level)
            attempt()
