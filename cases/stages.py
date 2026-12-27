"""When a case moved from one stage to the next, and the time it spent in each.

A case's stage is worked out from its records and never stored (cases.status). What those records
cannot tell later is when the stage changed: a slide rejected and cut again, or a case sent back
from review, leaves no single time at which the case became ready. So each change that can move a
case records the stage it left the case at, in its own transaction and under the case's lock:

- accession starts the history (`start`);
- a service that takes `case_id` wears `follow`; another calls `note` once its rows are written.

A StageChange is added only when the stage differs from the last one recorded, and is never changed
or deleted. Closed stages are not recorded: signing and cancellation keep their own times. A case
accessioned before this history existed has none and never starts one, since its earlier stages are
unknown: it is not timed.

Time in each stage. `spent` gives a query the elapsed time a case spent, up to its first signing:

- accessioning: from receipt until the case was recorded;
- grossing: until every part is grossed (Accessioned and At grossing). On a cytology case this is
  the wait for its first preparation, and on a clinical case the wait for its reviewed results;
  outside material that needs no grossing has none;
- histology: In histology, again after a return from review, and Further work ordered before
  signing. Cytology screening falls here, since the case is not ready for review until it is done;
- review: Ready for review.

A stage visited twice counts both visits, and one never entered is null, not zero. Times are
elapsed clock time, nights and closed days included. A clock that stepped back gives zero for that
visit, never a negative time.
"""

from datetime import timedelta
from functools import wraps

from django.db import connection
from django.db.models import F, Min, Q, Sum
from django.db.models.functions import Coalesce, Greatest
from django.utils import timezone

from further_work.status import FURTHER_WORK
from histology.status import AT_GROSSING, IN_HISTOLOGY, READY_FOR_REVIEW

from .models import Case, StageChange
from .status import ACCESSIONED, open_codes, with_status

# The columns of the time in each stage, in the order a case passes them, and the statuses each
# one covers after accessioning.
SPENT = {
    "accessioning": "Accessioning",
    "grossing": "Grossing",
    "histology": "Histology",
    "review": "Review",
}
COVERS = {
    "grossing": (ACCESSIONED, AT_GROSSING),
    "histology": (IN_HISTOLOGY, FURTHER_WORK),
    "review": (READY_FOR_REVIEW,),
}
NO_TIME = timedelta(0)


def start(case_id, *, outside):
    """Start the history of a case accessioned in this transaction. Nothing is grossed or prepared
    yet, so it is Accessioned; outside material (`outside`) can need no grossing and start later."""
    _record(case_id, _stage(case_id) if outside else ACCESSIONED)


def note(case_id):
    """Record the stage the case is at now, if it changed. The caller holds the case's lock and has
    written its change."""
    if not connection.in_atomic_block:
        raise RuntimeError("Record a stage within the transaction that changes the case.")
    latest = (
        StageChange.objects.filter(case_id=case_id).order_by("-pk").values("pk", "stage").first()
    )
    if latest is None:
        return
    stage = _stage(case_id)
    if stage in open_codes() and stage != latest["stage"]:
        _record(case_id, stage, latest["pk"])


def _stage(case_id):
    return with_status(Case.objects.filter(pk=case_id)).values_list("status", flat=True).get()


def _record(case_id, stage, previous_id=None):
    StageChange.objects.create(
        case_id=case_id, stage=stage, previous_id=previous_id, reached_at=timezone.now()
    )


def follow(change):
    """Wrap a service that changes one case, given as `case_id`, inside its transaction (below
    `transaction.atomic`): note the stage it leaves the case at."""

    @wraps(change)
    def followed(*args, **kwargs):
        result = change(*args, **kwargs)
        case_id = kwargs["case_id"]
        note(getattr(case_id, "pk", case_id))
        return result

    return followed


def spent(path, ended):
    """Aggregates for rows that reach their case by the ORM `path`: the time in each stage (SPENT)
    up to `ended`. All are null for a case that is not timed."""
    changes = f"{path}stage_changes"
    reached = F(f"{changes}__reached_at")
    left = Coalesce(F(f"{changes}__next__reached_at"), ended)
    spell = Greatest(left - reached, NO_TIME)
    recorded = Q(**{f"{changes}__isnull": False, f"{changes}__previous__isnull": True})
    return {
        "accessioning": Min(Greatest(reached - F(f"{path}received_at"), NO_TIME), filter=recorded),
        **{
            key: Sum(spell, filter=Q(**{f"{changes}__stage__in": codes}))
            for key, codes in COVERS.items()
        },
    }
