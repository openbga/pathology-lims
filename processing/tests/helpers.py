"""Take the same signed evidence as the operator, using only synthetic identifiers."""

from processing import selectors, services


def start_args(user, *blocks):
    fields = dict(processor="Example processor", program="Demo P", block_ids=[b.pk for b in blocks])
    page = selectors.review(user, **fields)
    return dict(actor=user, token=page.token, **fields)


def start(user, *blocks):
    return services.start(**start_args(user, *blocks))


def scan_args(user, run_id, index=0):
    row = selectors.workspace(user, run_id=run_id).rows[index]
    return dict(
        actor=user,
        run_id=run_id,
        expected_id=row.expected_id,
        token=row.token,
        identifier=row.item.identifier,
    )


def scan(user, run_id, index=0):
    return services.scan(**scan_args(user, run_id, index))


def end_args(user, run_id):
    return dict(actor=user, run_id=run_id, token=selectors.workspace(user, run_id=run_id).end_token)


def embed_args(user, case, block):
    row = selectors.case_blocks(user, case.pk)[block.pk]
    return dict(actor=user, case_id=case.pk, block_id=block.pk, token=row.embed_token)
