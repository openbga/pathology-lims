"""Review and submit the same synthetic facts as a bench operator."""

from stain_runs import selectors, services


def start_args(user, *slides):
    fields = dict(stainer="Example bench", slide_ids=[slide.pk for slide in slides])
    page = selectors.review(user, **fields)
    return dict(
        actor=user, token=page.token, fluorescent=False if page.asks_fluorescent else None, **fields
    )


def start(user, *slides):
    return services.start(**start_args(user, *slides))


def scan_args(user, run_id, slide):
    page = selectors.workspace(user, run_id=run_id)
    row = next(row for row in page.rows if row.item.pk == slide.pk)
    return dict(
        actor=user,
        run_id=run_id,
        expected_id=row.expected_id,
        token=row.token,
        identifier=row.item.identifier,
    )


def scan(user, run_id, slide):
    return services.scan(**scan_args(user, run_id, slide))


def end_args(user, run_id, **fields):
    page = selectors.workspace(user, run_id=run_id)
    return dict(actor=user, run_id=run_id, token=page.end_token, **fields)


def abandon_args(user, run_id):
    page = selectors.workspace(user, run_id=run_id)
    return dict(actor=user, run_id=run_id, token=page.abandon_token, reason="Example reason.")


def close(user, run_id, reaction="acceptable"):
    fields = dict(reaction=reaction, control_reference="" if reaction == "missing" else "ZZ-001")
    return services.end(**end_args(user, run_id, **fields))
