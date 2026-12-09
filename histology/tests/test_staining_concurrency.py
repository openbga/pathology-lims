"""Competing staining, checking, rejecting, cutting again and sending back use independent
PostgreSQL connections and the real services. No race may end in a deadlock or a lock timeout,
and the rows left must be consistent with the events written."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.db import OperationalError, connections
from django.db.models import Max

from accounts.models import User
from cases.status import status_of
from catalog.models import Stain
from core.models import AuditEvent
from histology.checking import (
    mark_ready_again,
    record_checked,
    record_stained,
    reject_slide,
    send_back,
)
from histology.microtomy import Cut, cut_again, cut_slides
from histology.models import Block, SendBack, Slide

pytestmark = pytest.mark.django_db(transaction=True)


def seen(case_id):
    """How many times the case was sent back: the claim a send-back form carries."""
    from histology.models import SendBack

    return SendBack.objects.filter(case_id=case_id).count()


def race(jobs):
    """Run each job together; return ('ok', value) or ('refused', error) for each, failing on any
    database error (a deadlock or lock timeout)."""
    start = Barrier(len(jobs))

    def run(job):
        try:
            start.wait(timeout=10)
            try:
                return "ok", job()
            except ValidationError as exc:
                return "refused", exc
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(jobs)) as workers:
        futures = [workers.submit(run, job) for job in jobs]
        results = []
        for future in futures:
            try:
                results.append(future.result(timeout=60))
            except OperationalError as exc:
                pytest.fail(f"database error: {exc}")
    return results


def kinds(results):
    return [kind for kind, _ in results]


def fresh(user):
    """The account as the thread's own connection reads it."""
    return User.objects.get(pk=user.pk)


@pytest.fixture
def blocks(grossed, parts):
    return list(Block.objects.filter(part=parts[0]).order_by("number"))


@pytest.fixture
def slide(histotechnologist, case, blocks, he):
    return cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(blocks[0].pk, 1, 1)],
        kind="initial",
        stain=Stain.objects.get(code="HE").pk,
    )[0]


@pytest.fixture
def ready(histotechnologist, assistant, case, parts, blocks, slide):
    """Part B is grossed too, and every slide (A1-1, A2-1, B1-1) is stained and checked."""
    from histology.services import gross_part

    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=parts[1].pk,
        description="Received in formalin.",
        submission="entire",
        tissue_kept=False,
        blocks=["Single"],
    )
    stain = Stain.objects.get(code="HE").pk
    for block in (blocks[1], Block.objects.get(part=parts[1])):
        cut_slides(
            actor=histotechnologist,
            case_id=case.pk,
            cuts=[Cut(block.pk, 1, 1)],
            kind="initial",
            stain=stain,
        )
    ids = list(Slide.objects.values_list("pk", flat=True))
    record_stained(actor=histotechnologist, case_id=case.pk, slides=ids)
    record_checked(actor=histotechnologist, case_id=case.pk, slides=ids)
    assert status_of(histotechnologist, case) == "ready_for_review"
    return ids


def stainer(user, case, slide):
    def job():
        return record_stained(actor=fresh(user), case_id=case.pk, slides=[slide.pk])

    return job


def checker(user, case, slide):
    def job():
        return record_checked(actor=fresh(user), case_id=case.pk, slides=[slide.pk])

    return job


def rejecter(user, case, slide, *, revision, to_cut_again=True):
    def job():
        return reject_slide(
            actor=fresh(user),
            case_id=case.pk,
            slide_id=slide.pk,
            expected_revision=revision,
            reason="Folded section.",
            to_cut_again=to_cut_again,
        )

    return job


@pytest.mark.parametrize("attempt", range(3))
def test_two_people_record_the_same_slide_stained_at_once(
    attempt, histotechnologist, supervisor, case, slide
):
    results = race([stainer(histotechnologist, case, slide), stainer(supervisor, case, slide)])
    assert sorted(kinds(results)) == ["ok", "refused"]
    refusal = next(value for kind, value in results if kind == "refused")
    assert "A1-1" in refusal.messages[0] and "stained already" in refusal.messages[0]
    stained = Slide.objects.get(pk=slide.pk)
    winner = histotechnologist if results[0][0] == "ok" else supervisor
    assert stained.stained_by_id == winner.pk and stained.revision == 2
    assert AuditEvent.objects.filter(action="slide.stained").count() == 1


@pytest.mark.parametrize("attempt", range(3))
def test_two_people_record_the_same_slide_checked_at_once(
    attempt, histotechnologist, supervisor, case, slide
):
    record_stained(actor=histotechnologist, case_id=case.pk, slides=[slide.pk])
    results = race([checker(histotechnologist, case, slide), checker(supervisor, case, slide)])
    assert sorted(kinds(results)) == ["ok", "refused"]
    assert Slide.objects.get(pk=slide.pk).checked_at is not None
    assert AuditEvent.objects.filter(action="slide.checked").count() == 1


@pytest.mark.parametrize("attempt", range(4))
def test_rejecting_and_checking_the_same_slide_are_serialized(
    attempt, histotechnologist, supervisor, case, slide
):
    record_stained(actor=histotechnologist, case_id=case.pk, slides=[slide.pk])
    revision = Slide.objects.get(pk=slide.pk).revision
    check_result, reject_result = race(
        [
            checker(histotechnologist, case, slide),
            rejecter(supervisor, case, slide, revision=revision),
        ]
    )
    # Whichever came second finds the slide changed: checked then a stale rejection, or rejected
    # then a slide with no further step.
    assert sorted([check_result[0], reject_result[0]]) == ["ok", "refused"]
    final = Slide.objects.get(pk=slide.pk)
    assert (final.checked_at is not None) is (check_result[0] == "ok")
    assert (final.rejected_at is not None) is (reject_result[0] == "ok")
    assert not (final.checked_at and final.rejected_at)
    assert final.revision == 3
    assert AuditEvent.objects.filter(action__in=["slide.checked", "slide.rejected"]).count() == 1


@pytest.mark.parametrize("attempt", range(4))
def test_rejecting_and_staining_the_same_slide_are_serialized(
    attempt, histotechnologist, supervisor, case, slide
):
    stain_result, reject_result = race(
        [
            stainer(histotechnologist, case, slide),
            rejecter(supervisor, case, slide, revision=slide.revision),
        ]
    )
    assert sorted([stain_result[0], reject_result[0]]) == ["ok", "refused"]
    final = Slide.objects.get(pk=slide.pk)
    assert (final.stained_at is not None) is (stain_result[0] == "ok")
    assert (final.rejected_at is not None) is (reject_result[0] == "ok")


@pytest.mark.parametrize("attempt", range(4))
def test_sending_back_and_rejecting_a_slide_of_the_same_ready_case_are_serialized(
    attempt, histotechnologist, pathologist, case, ready
):
    target = Slide.objects.get(pk=ready[0])
    send_result, reject_result = race(
        [
            lambda: send_back(
                actor=fresh(pathologist),
                case_id=case.pk,
                reason="A slide is broken.",
                seen_send_backs=seen(case.pk),
            ),
            rejecter(histotechnologist, case, target, revision=target.revision),
        ]
    )
    # The rejection needs only the slide; the send-back needs the case ready, which a rejection to
    # cut again that came first ends.
    assert reject_result[0] == "ok"
    assert Slide.objects.get(pk=target.pk).rejected_at is not None
    if send_result[0] == "ok":
        assert SendBack.objects.filter(case=case, resolved_at__isnull=True).count() == 1
    else:
        assert "not ready for review" in send_result[1].messages[0]
        assert not SendBack.objects.exists()
    assert status_of(histotechnologist, case) == "in_histology"
    assert AuditEvent.objects.filter(action="case.sent_back").count() == SendBack.objects.count()


@pytest.mark.parametrize("attempt", range(3))
def test_two_people_send_the_same_ready_case_back_at_once(
    attempt, pathologist, supervisor, case, ready
):
    def sender(user, reason):
        return lambda: send_back(
            actor=fresh(user), case_id=case.pk, reason=reason, seen_send_backs=seen(case.pk)
        )

    results = race([sender(pathologist, "First."), sender(supervisor, "Second.")])
    assert sorted(kinds(results)) == ["ok", "refused"]
    assert SendBack.objects.count() == 1
    assert AuditEvent.objects.filter(action="case.sent_back").count() == 1


@pytest.mark.parametrize("attempt", range(3))
def test_cutting_the_same_rejected_slide_again_twice_makes_one_slide(
    attempt, histotechnologist, supervisor, case, slide
):
    reject_slide(
        actor=histotechnologist,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=1,
        reason="Folded section.",
        to_cut_again=True,
    )
    stain = Stain.objects.get(code="HE").pk

    def again(user):
        def job():
            return cut_again(
                actor=fresh(user), case_id=case.pk, slide_id=slide.pk, first=2, stain=stain
            )

        return job

    results = race([again(histotechnologist), again(supervisor)])
    assert sorted(kinds(results)) == ["ok", "refused"]
    assert Slide.objects.filter(replaces=slide).count() == 1
    assert Slide.objects.aggregate(top=Max("number"))["top"] == 2
    assert AuditEvent.objects.filter(action="slide.cut_again").count() == 1


@pytest.mark.parametrize("attempt", range(3))
def test_two_people_mark_the_same_send_back_ready_again_at_once(
    attempt, histotechnologist, supervisor, pathologist, case, ready
):
    found = send_back(
        actor=pathologist, case_id=case.pk, reason="Mislabelled.", seen_send_backs=seen(case.pk)
    )

    def resolver(user):
        return lambda: mark_ready_again(actor=fresh(user), case_id=case.pk, send_back_id=found.pk)

    results = race([resolver(histotechnologist), resolver(supervisor)])
    assert sorted(kinds(results)) == ["ok", "refused"]
    assert AuditEvent.objects.filter(action="case.ready_again").count() == 1
    assert status_of(histotechnologist, case) == "ready_for_review"


@pytest.mark.parametrize("attempt", range(3))
def test_marking_ready_again_while_a_slide_is_rejected_is_serialized(
    attempt, histotechnologist, supervisor, pathologist, case, ready
):
    found = send_back(
        actor=pathologist, case_id=case.pk, reason="Mislabelled.", seen_send_backs=seen(case.pk)
    )
    target = Slide.objects.get(pk=ready[0])
    resolve_result, reject_result = race(
        [
            lambda: mark_ready_again(
                actor=fresh(histotechnologist), case_id=case.pk, send_back_id=found.pk
            ),
            rejecter(supervisor, case, target, revision=target.revision),
        ]
    )
    assert reject_result[0] == "ok"
    resolved = SendBack.objects.get(pk=found.pk).resolved_at is not None
    assert resolved is (resolve_result[0] == "ok")
    if not resolved:
        assert "not complete" in resolve_result[1].messages[0]
    # Marked ready first, the case is ready for review only until the rejection to cut again.
    assert status_of(histotechnologist, case) == "in_histology"
