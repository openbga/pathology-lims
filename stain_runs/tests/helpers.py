"""Review and submit the same synthetic facts as a bench operator."""

from contextlib import contextmanager
from unittest.mock import patch

from django.contrib.postgres.fields import ArrayField
from django.db import connection
from django.db.models import JSONField, Value

from clinical.tests.upgrades import before_clinical_results
from histology import seed as histology_seed
from stain_runs import eligibility, selectors, services
from stain_runs.models import Lot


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


@contextmanager
def before_lots():
    """Run the bench on a historical schema without the lots table."""
    assert Lot._meta.db_table not in connection.introspection.table_names()
    no_lots = Value([], output_field=ArrayField(JSONField()))
    with (
        before_clinical_results(),
        patch.object(eligibility, "of_run", return_value=no_lots),
        patch.object(selectors, "_lot_entries", return_value=()),
        patch.object(histology_seed, "_seed_lots"),
    ):
        yield
