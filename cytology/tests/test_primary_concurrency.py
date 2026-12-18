"""Real competing writes must settle before the waiting action rechecks its evidence."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from cases.models import Case
from cases.tests.test_correction_services import cancel, correct_part, move
from cases.tests.test_patient_merges import duplicate as duplicate
from cytology.gynecology import record_history
from cytology.models import GynecologyScreen, GynecologyScreenSlide
from cytology.primary import primary_state, record_primary
from histology.tests.conftest import he as he
from histology.tests.test_staining_services import reject
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

from .primary_helpers import choices, form, grant, revise, screen
from .test_gynecology_history import form as history_form
from .test_primary import events
from .test_primary import marked as marked
from .test_primary import offered as offered

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("commit", [True, False])
def test_attempted_double_entry_observes_commit_or_rollback(
    marked, offered, screener, make_user, commit
):
    other = make_user("second-screener", "cytotechnologist")
    first = form(screener, marked, *offered)
    second = partial(record_primary, **form(other, marked, *offered))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            record_primary(**first)
            pid, pending = submit(pool, second)
            wait_for_block(pid, backend_pid(), pending)
            if not commit:
                transaction.set_rollback(True)
        if commit:
            with pytest.raises(ValidationError) as error:
                pending.result(timeout=WAIT)
            assert error.value.code == "stale"
        else:
            assert pending.result(timeout=WAIT).recorded_by == other
    saved = GynecologyScreen.objects.get()
    assert saved.recorded_by == (screener if commit else other)
    assert events().get().actor_id == saved.recorded_by_id
    assert saved.slides.count() == GynecologyScreenSlide.objects.count() == 2


@pytest.mark.parametrize(
    "change", ["role", "disable", "catalog", "history", "hold", "source", "slide", "move", "close"]
)
def test_waiting_save_rechecks_each_committed_change(
    change,
    marked,
    offered,
    screener,
    accessioner,
    supervisor,
    histotechnologist,
    reason,
    duplicate,
    patient,
):
    attempt = partial(record_primary, **form(screener, marked, *offered))
    part = marked.parts.first()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "role":
                screener.groups.clear()
            elif change == "disable":
                screener.is_active = False
                screener.save(update_fields=["is_active"])
            elif change == "catalog":
                old = offered[1]
                changed = revise(supervisor, old, wording="Different example.")
                revise(supervisor, changed, wording=old.wording)
            elif change == "history":
                record_history(
                    **history_form(accessioner, marked), treatment="Answer", reason="Updated."
                )
            elif change == "hold":
                issue = raised(accessioner, marked, reason)
                decided(accessioner, issue)
            elif change == "source":
                correct_part(accessioner, marked, part, site_text="New source")
            elif change == "slide":
                reject(histotechnologist, marked, part.slides.get())
            elif change == "move":
                move(supervisor, marked, patient, duplicate)
            else:
                cancel(accessioner, marked)
            pid, pending = submit(pool, attempt)
            wait_for_block(pid, backend_pid(), pending)
        if change in ("role", "disable"):
            with pytest.raises(PermissionDenied):
                pending.result(timeout=WAIT)
        else:
            with pytest.raises(ValidationError) as error:
                pending.result(timeout=WAIT)
            assert error.value.code == {"catalog": "changed", "close": "closed"}.get(
                change, "stale"
            )
    assert not GynecologyScreen.objects.exists() and not GynecologyScreenSlide.objects.exists()
    assert not events().exists()


@pytest.mark.parametrize("change", ["correction", "withdrawal"])
def test_open_void_rechecks_the_current_head_and_release_decision(
    marked, offered, screener, supervisor, change
):
    grant(supervisor, screener)
    first = screen(screener, marked, *offered)
    assert primary_state(marked.pk).route == "direct"
    attempt = partial(record_primary, **form(screener, marked, action="void", reason="Old page."))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "correction":
                newer = screen(
                    screener,
                    marked,
                    *choices(supervisor, suffix="B"),
                    action="correct",
                    reason="Updated.",
                )
            else:
                newer = first
                grant(supervisor, screener, False)
                Case.objects.select_for_update().get(pk=marked.pk)
            pid, pending = submit(pool, attempt)
            wait_for_block(pid, backend_pid(), pending)
        with pytest.raises(ValidationError) as error:
            pending.result(timeout=WAIT)
        assert error.value.code == "stale"
    state = primary_state(marked.pk)
    assert state.head_id == newer.pk and state.covered
    assert state.route == ("confirmation" if change == "withdrawal" else "direct")
    assert events().count() == newer.number
