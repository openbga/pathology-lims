"""The demonstration seed, app by app (seed_demo runs it; reset_demo runs seed_demo).

Each app in SEED_APPS has a `seed.py` with two functions taking a SeedContext:
`seed_setup(ctx)` (configuration: catalogs, settings) and `seed_records(ctx)` (organizations,
portal accounts, and the records feature work adds). All setups run first, then all records,
each phase in SEED_APPS order, which follows the apps' dependencies. Seeds write through the
apps' audited services, create their records once, and use synthetic data only. A database reset
by reset_demo has lost rows that data migrations created, so a setup recreates what it needs.
"""

from dataclasses import dataclass, field
from importlib import import_module
from typing import Any

# In dependency order: feature apps add themselves after the apps their seed reads.
SEED_APPS = (
    "clients",
    "catalog",
    "patients",
    "cases",
    "histology",
    "cytology",
    "custody",
    "referrals",
    "processing",
    "labels",
    "signout",
    "codes",  # codes a part site of a case the signout seed takes (codes.seed)
    "emergency",
    "access_review",
    "requisitions",
    "reports",
    "snippets",
    "further_work",
    "retention",  # holds a demonstration case (retention.seed)
    "archive",  # demonstration boxes (archive.seed)
    "portal_orders",  # orders of demo_client (portal_orders.seed)
    "outages",  # paper receipts of an invented outage (outages.seed)
    "external_systems",  # an image link and an order number (external_systems.seed)
    "outbound",  # an export target (outbound.seed)
    "reportable",  # a list of reportable tumors (reportable.seed)
    "clinical",  # a clinical case with ordered tests (clinical.seed)
    "billing",  # bill-to and coverage of demonstration cases (billing.seed)
)
PHASES = ("seed_setup", "seed_records")


@dataclass(frozen=True)
class SeedContext:
    password: str  # DEMO_PASSWORD, for the portal accounts a seed creates
    stdout: Any = None
    # What a seed created in this run, for a later seed to use by identity rather than look up
    # again by a code someone may have reused: {"clients": {account code: Client}}.
    created: dict = field(default_factory=dict)
    # The seed's day, read once for the run (accounts.grant_ends.later_today): the ends it sets
    # count from it, so a run that crosses midnight gives them one day. None: read when needed.
    day: Any = None


def run_seed(ctx):
    for phase in PHASES:
        for app in SEED_APPS:
            getattr(import_module(f"{app}.seed"), phase)(ctx)
