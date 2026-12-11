"""A case's status, worked out from its parts and never stored.

Each stage a case passes is registered here, in order, by the app that records it: this app
registers the first, Accessioned (every part is recorded); a later app adds its own stage with
`register_stage`, giving the condition, a Q on Case, under which a case has reached it (worked out
from its parts' own records with Exists, for example "every part has its grossing record"). A
case's status is the last registered stage whose condition holds, so stages are registered in the
order a case passes them.

Two keyword-only marks on a stage:

- `closed=True`: a case at this stage is no longer open. The case list's Open choice and the
  dashboards' work in progress leave it out, and a case that has reached a closed stage takes no
  more corrections, no move and no cancellation (closed(), cases.corrections). Sign-out registers
  its stage this way.
- `first=True`: the stage takes precedence over every stage not so marked, whoever registered it
  and in whatever order: its condition is tested first. Such a stage is kept apart from STAGES
  (PRECEDING), so STAGES stays the order a case passes and what reads it (the stages before Ready
  for review, say) never meets it. Cancelled is the one such stage: this app registers it
  (CANCELLED), so a cancelled case reads Cancelled whatever its histology, assignment or later
  state.

`with_status(queryset)` adds the status to each case as `status` (one SQL expression, so a list
filters and sorts on it without reading parts one by one); `status_of(user, case)` reads one case's.
"""

from dataclasses import dataclass

from django.db.models import Case as Conditional
from django.db.models import CharField, Exists, OuterRef, Q, Value, When


@dataclass(frozen=True)
class Stage:
    code: str
    label: str
    reached: Q  # on Case: the case has reached this stage
    closed: bool = False  # a case at this stage is no longer open (signed out, say)
    first: bool = False  # tested before the stages not so marked (Cancelled)


ACCESSIONED = "accessioned"
CANCELLED = "cancelled"
STAGES = [Stage(ACCESSIONED, "Accessioned", Q())]
# The stages registered with `first=True`, tested before STAGES, in registration order.
PRECEDING = []
# The case list's choice of every stage before sign-out: the stages not registered as closed.
OPEN = "open"
OPEN_LABEL = "Open (before sign-out)"


def register_stage(code, label, reached, *, closed=False, first=False):
    """Add a stage after those registered so far (an app's AppConfig.ready()). Registering the same
    code again replaces it in place. `closed` marks a stage after which a case is no longer open
    (signed out): the Open choice and the dashboards' work in progress leave such cases out, and
    such a case takes no more corrections. `first` gives the stage precedence over every stage not
    so marked (Cancelled)."""
    stage = Stage(code, label, reached, closed, first)
    kept, other = (PRECEDING, STAGES) if first else (STAGES, PRECEDING)
    other[:] = [existing for existing in other if existing.code != code]
    for index, existing in enumerate(kept):
        if existing.code == code:
            kept[index] = stage
            return
    kept.append(stage)


# A cancelled case (cases.corrections.cancel_case) reads Cancelled, whatever else holds.
register_stage(CANCELLED, "Cancelled", Q(cancelled_at__isnull=False), closed=True, first=True)


def choices():
    """The stages in the order a case passes them, the stages that take precedence last."""
    return [(stage.code, stage.label) for stage in STAGES + PRECEDING]


def open_codes():
    """The codes of the stages a case is open at, in order: the stages a case passes, then a stage
    that takes precedence and is not closed (Cancelled is closed)."""
    return [stage.code for stage in open_stages()]


def open_stages():
    return [stage for stage in STAGES + PRECEDING if not stage.closed]


def closed():
    """A condition on Case: it has reached a closed stage (signed out, or cancelled), so it takes
    no more work (cases.services.lock_case_parts), no correction, no move and no cancellation."""
    condition = Q(pk__in=[])
    for stage in STAGES + PRECEDING:
        if stage.closed:
            condition |= stage.reached
    return condition


def label_of(code):
    return next((stage.label for stage in STAGES + PRECEDING if stage.code == code), code)


def is_closed(code):
    """Whether a case at stage `code` (its status) is closed: a registered stage that is not one
    of the open ones."""
    return code in dict(choices()) and code not in open_codes()


def status_expression():
    """The SQL expression of a case's status: the first stage marked `first` whose condition holds,
    else the last other stage whose condition holds."""
    preceding = [When(stage.reached, then=Value(stage.code)) for stage in PRECEDING]
    later = [When(stage.reached, then=Value(stage.code)) for stage in reversed(STAGES[1:])]
    from .models import Part

    recorded = Part.objects.filter(case_id=OuterRef("pk"))
    return Conditional(
        *preceding,
        *later,
        When(Exists(recorded), then=Value(ACCESSIONED)),
        output_field=CharField(),
    )


def with_status(queryset):
    return queryset.annotate(status=status_expression())


def status_of(user, case):
    """The status code of `case` (a Case or its id), read now; a cancelled one's too."""
    from .selectors import case_records

    pk = getattr(case, "pk", case)
    return with_status(case_records(user).filter(pk=pk)).values_list("status", flat=True).get()
