"""A return is an exact, independent physical obligation for each receipt."""

import pytest

from consultations import return_guards as guards
from consultations import return_selectors as selectors
from consultations import returns
from consultations.models import ReturnAction, ReturnBatch
from custody.models import Action, CustodyEvent
from custody.selectors import case_panel

from .arrivals import consultation_args as consultation_args
from .return_helpers import cancel, commit_checks, submit
from .return_helpers import mixed as mixed
from .return_helpers import outside as outside

pytestmark = pytest.mark.django_db


def test_partial_return_correction_void_and_completion(mixed, outside, supervisor, billing):
    page = selectors.options(supervisor, mixed.pk)
    assert len(page.owed) == 3 and not page.actionable and not page.token
    assert len(case_panel(supervisor, mixed)) == 3
    cancel(supervisor, mixed)
    block, slide, tissue = selectors.options(supervisor, mixed.pk).actionable
    post = submit(supervisor, mixed, outside, slide, tissue)
    batch = returns.record(**post)
    commit_checks()
    assert returns.record(**post) == batch
    assert ReturnBatch.objects.count() == 1
    assert set(guards.effective().values_list("receipt_id", flat=True)) == {slide.pk, tissue.pk}
    assert tuple(selectors.owed(billing, mixed.pk).values_list("pk", flat=True)) == (block.pk,)
    page = selectors.options(supervisor, mixed.pk)
    assert page.actionable == page.owed == (block,)
    assert not selectors.options(billing, mixed.pk).actionable
    [sent] = page.batches
    assert sent.current.action == ReturnAction.RETURNED and sent.pk == batch.pk
    assert sent.correct_token and sent.void_token and sent.location == str(outside)
    assert [i.pk for i in sent.items] == [slide.pk, tissue.pk]
    assert CustodyEvent.objects.filter(action=Action.SENT).count() == 2
    for line in batch.lines.all():
        event = line.sent
        assert event.previous_id == line.receipt.placement_id
        assert event.actor == event.relinquished_by == event.handler == supervisor
        assert event.received_by_id is None and event.destination.location == outside
    common = dict(actor=supervisor, case_id=mixed.pk, batch_id=batch.pk)
    changes = dict(
        **common,
        token=sent.correct_token,
        reason="Correct the courier name.",
        returned_on=sent.current.returned_on,
        carrier="Example courier B",
    )
    revision = returns.correct(**changes)
    assert returns.correct(**changes) == revision
    commit_checks()
    assert CustodyEvent.objects.filter(action=Action.SENT).count() == 2
    [corrected] = selectors.options(supervisor, mixed.pk).batches
    assert tuple(r.carrier for r in corrected.revisions) == ("Example courier", "Example courier B")
    decision = dict(**common, token=corrected.void_token, reason="Recorded on the wrong case.")
    void = returns.void(**decision)
    assert returns.void(**decision) == void
    commit_checks()
    restored = selectors.options(supervisor, mixed.pk)
    assert restored.owed == restored.actionable == restored.items
    assert restored.batches[0].voided and not restored.batches[0].correct_token
    assert not guards.effective().exists()
    assert CustodyEvent.objects.filter(action=Action.CORRECTED).count() == 2
    for row in CustodyEvent.objects.filter(action=Action.CORRECTED):
        assert row.previous.action == Action.SENT and row.destination == row.previous.source
        assert row.handled_at == row.previous.handled_at and row.reason == decision["reason"]
    returns.record(**submit(supervisor, mixed, outside))
    commit_checks()
    assert not selectors.options(billing, mixed.pk).owed and guards.effective().count() == 3
