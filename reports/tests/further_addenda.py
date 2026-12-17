"""Synthetic requests through the same choices and services as a signed case."""

from further_work import links, selectors, services
from further_work.models import Kind
from reports.services import preview_addendum
from reports.tests.addenda import addendum

TEXT = "Additional signed note."
RESULTS = "Synthetic result recorded."
REASON = "Synthetic request for further work."


def request_for(actor, case, target=None):
    choices = selectors.options(actor, case.pk)
    return {
        "actor": actor,
        "case_id": case.pk,
        "token": choices.token,
        "source": next(row.key for row in choices.sources if row.slide_id is None),
        "target_id": target.pk if target else None,
        "kind": Kind.UNSTAINED,
        "reason": REASON,
    }


def step(actor, order, name):
    current = selectors.detail(actor, order.case_id, order.pk)
    return {
        "actor": actor,
        "case_id": order.case_id,
        "order_id": order.pk,
        "token": current.tokens[name],
    }


def complete(actor, bench, case, target):
    order = services.place(**request_for(actor, case, target))
    services.produce(**step(bench, order, "produce"))
    completion = selectors.detail(actor, case.pk, order.pk).completion_id
    selected = links.for_addendum(actor, case.pk, completion)
    assert selected is not None
    return selected


def review(actor, case, target, completion_id, *, results=RESULTS):
    return preview_addendum(
        actor, case.pk, target.pk, text=TEXT, results=results, completion_id=completion_id
    )


def issue(actor, case, target, completion_id, *, results=RESULTS, **options):
    return addendum(
        actor, case, target, text=TEXT, results=results, completion_id=completion_id, **options
    )
