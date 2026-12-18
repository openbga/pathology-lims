"""Late selection and signature serialize on the supplemental case itself."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Event

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction

from cytology.rescreen import hold_selection, mark_higher_risk, rescreen_state, review
from cytology.tests.conftest import screener as screener
from cytology.tests.primary_helpers import choices, grant, ready_case, revise, screen
from cytology.tests.rescreen_helpers import configure, decide, draw, rescreen
from reports import services
from reports.gynecology_release import NEEDS_SCREEN
from reports.models import GynecologyRelease, ReportVersion
from reports.selectors import preview_gynecology
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import nothing_signed
from reports.tests.gynecology_helpers import issue, supervise
from reports.tests.test_gynecology_release import assign
from reports.tests.test_gynecology_release import ready as ready
from reports.tests.test_rescreen_release import discrepancy as discrepancy
from reports.tests.test_rescreen_release import reviewer as reviewer
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("synthetic_pdf")]


@pytest.fixture
def pair(
    ready, screener, make_user, supervisor, accessioner, accession_args, histotechnologist, he
):
    """Two different authors in a genuine draw. One winner and one eligible original."""
    second = make_user("another-primary", "cytotechnologist")
    other = ready_case(accessioner, accession_args, second, histotechnologist, he, parts=1)
    configure(make_user("draw-administrator", "admin"))
    interpretation, adequacy = choices(supervisor)
    cases = [(screener, ready), (second, other)]
    for author, case in cases:
        grant(supervisor, author)
        screen(author, case, interpretation, adequacy)
    draw(screener, ready)
    if rescreen_state(ready.pk).stage == "clear":
        cases.reverse()
    (author, selected), (signer, candidate) = cases
    assert rescreen_state(selected.pk).stage == "waiting"
    assert rescreen_state(candidate.pk).route == "direct"
    mark = partial(
        mark_higher_risk,
        actor=author,
        case_id=selected.pk,
        evidence=review(author, selected.pk).mark_evidence,
        reason="Example later mark.",
    )
    signing = partial(issue, signer, candidate, seen=preview_gynecology(signer, candidate.pk).seen)
    return mark, signing, signer, candidate


def test_late_mark_commits_first_and_waiting_signer_must_review_the_added_case(pair, reviewer):
    mark, signing, signer, case = pair
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            extra = mark()
            assert extra.supplement.case_id == case.pk
            pid, waiting = submit(pool, signing)
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(ValidationError, match=NEEDS_SCREEN):
            waiting.result(timeout=WAIT)
    assert nothing_signed() and not GynecologyRelease.objects.exists()
    assert rescreen_state(case.pk).stage == "waiting"
    result = rescreen(reviewer, case)
    with pytest.raises(ValidationError, match=services.CHANGED):
        signing()
    assert issue(signer, case).sequence == 1
    assert GynecologyRelease.objects.get().result == result


def test_signature_commits_first_and_the_mark_never_reopens_the_issued_case(pair, monkeypatch):
    mark, signing, _, case = pair
    rendering, release = Event(), Event()
    render = services.render_pdf

    def pause(document):
        rendering.set()
        assert release.wait(timeout=WAIT)
        return render(document)

    monkeypatch.setattr(services, "render_pdf", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        owner, writing = submit(pool, signing)
        try:
            assert rendering.wait(timeout=WAIT)
            # The laboratory-wide selection lock stays available during rendering.
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '2s'")
                hold_selection()
            pid, waiting = submit(pool, mark)
            wait_for_block(pid, owner, waiting)
        finally:
            release.set()
        made = writing.result(timeout=WAIT)
        recorded = waiting.result(timeout=WAIT)
    assert recorded.exhausted and recorded.supplement_id is None
    assert ReportVersion.objects.get().pk == made.pk
    link = GynecologyRelease.objects.get()
    assert link.case_id == case.pk and link.result_id is None and link.decision_id is None


@pytest.mark.parametrize("change", ["decision", "declined choice", "review"])
def test_a_waiting_confirmation_never_substitutes_an_unheld_choice(
    ready, discrepancy, supervisor, signer, reviewer, change
):
    primary, result = discrepancy
    assign(ready, supervisor, supervise(signer))
    decide(supervise(supervisor), ready, primary.interpretation)
    shown = preview_gynecology(signer, ready.pk)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "decision":
                decide(supervisor, ready, result.interpretation)
            elif change == "declined choice":
                revise(supervisor, result.interpretation, position=4)
            else:
                rescreen(reviewer, ready, action="void")
            pid, waiting = submit(pool, partial(issue, signer, ready, seen=shown.seen))
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(ValidationError):
            waiting.result(timeout=WAIT)
    assert nothing_signed() and not GynecologyRelease.objects.exists()
