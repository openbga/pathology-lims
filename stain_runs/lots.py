"""Which lots a run used: its entries that no correction or removal replaced.

A lot has no register of its own. The same material name and lot number, compared without regard
to capitals, are the same lot on every run.
"""

from dataclasses import dataclass
from datetime import date

from django.contrib.postgres.expressions import ArraySubquery
from django.db.models import OuterRef
from django.db.models.functions import JSONObject

from cases.days import laboratory_date

from .models import Lot


@dataclass(frozen=True)
class UsedLot:
    pk: int
    name: str
    manufacturer: str
    lot_number: str
    expires_on: date
    expired: bool


def current():
    return Lot.objects.filter(replacement=None, removed=False)


def same_lot(lot):
    """Current entries for the same material and lot number, on any run."""
    return current().filter(name__iexact=lot.name, lot_number__iexact=lot.lot_number)


def expired(expires_on, started_at):
    """Past its expiry date on the laboratory date the run started. The last day still counts."""
    return expires_on < laboratory_date(started_at)


def of_run(run_id):
    """A subquery of the current lots of a run, so a slide's history needs no further query."""
    return ArraySubquery(
        current()
        .filter(run_id=OuterRef(run_id))
        .order_by("name", "lot_number", "pk")
        .values(
            facts=JSONObject(
                pk="pk",
                name="name",
                manufacturer="manufacturer",
                lot_number="lot_number",
                expires_on="expires_on",
            )
        )
    )


def used(facts, started_at):
    """Read back what of_run selected."""
    lots = []
    for row in facts:
        expires_on = date.fromisoformat(row["expires_on"])
        lots.append(
            UsedLot(**(row | {"expires_on": expires_on}), expired=expired(expires_on, started_at))
        )
    return tuple(lots)
