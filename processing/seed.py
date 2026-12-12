"""Synthetic open and ended processing runs, on examples created during this seed."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from cases.seed import demo_cases

from . import selectors, services
from .models import Run

EXAMPLES = ("DEMO-REQ-001", "DEMO-REQ-012")


def seed_setup(ctx):
    pass


def _start(actor, block_ids, processor, program):
    plan = {"processor": processor, "program": program, "block_ids": block_ids}
    review = selectors.review(actor, **plan)
    return services.start(actor=actor, token=review.token, **plan)


def _count(actor, pk, block_id):
    row = next(row for row in selectors.workspace(actor, run_id=pk).rows if row.item.pk == block_id)
    services.scan(
        actor=actor,
        run_id=pk,
        expected_id=row.expected_id,
        token=row.token,
        identifier=row.item.identifier,
    )
    return row


def _record_examples(actor, first, second):
    finished = _start(actor, [first], "Demo processor A", "Demo program A")
    counted = _count(actor, finished, first)
    review = selectors.workspace(actor, run_id=finished)
    services.end(actor=actor, run_id=finished, token=review.end_token)

    current = _start(actor, [first, second], "Demo processor B", "Demo program B")
    _count(actor, current, first)
    _count(actor, current, first)
    row = selectors.case_blocks(actor, counted.item.case_id)[counted.item.pk]
    services.embed(
        actor=actor, case_id=row.item.case_id, block_id=row.item.pk, token=row.embed_token
    )


def seed_records(ctx):
    new_clients = {client.pk for client in ctx.created.get("clients", {}).values()}
    if not new_clients:
        return
    examples = demo_cases(EXAMPLES)
    if any(key not in examples or examples[key].client_id not in new_clients for key in EXAMPLES):
        return
    actor = User.objects.filter(username="demo_histotechnologist", is_active=True).first()
    if actor is None:
        return
    try:
        with transaction.atomic():
            ids = []
            for key in EXAMPLES:
                cassette = (
                    selectors.available(actor)
                    .filter(part__case_id=examples[key].pk)
                    .values_list("pk", flat=True)
                    .first()
                )
                if cassette is None:
                    return
                ids.append(cassette)
            _record_examples(actor, *ids)
    except Run.DoesNotExist, PermissionDenied, ValidationError:
        if ctx.stdout:
            ctx.stdout.write(
                "Skipped the demonstration processing runs: the cassettes were unavailable."
            )
