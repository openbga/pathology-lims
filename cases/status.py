"""A case's status, worked out from its parts and never stored.

Each stage a case passes is registered here, in order, by the app that records it: this app
registers the first, Accessioned (every part is recorded); a later app adds its own stage with
`register_stage`, giving the condition, a Q on Case, under which a case has reached it (worked out
from its parts' own records with Exists, for example "every part has its grossing record"). A
case's status is the last registered stage whose condition holds, so stages are registered in the
order a case passes them.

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


ACCESSIONED = "accessioned"
STAGES = [Stage(ACCESSIONED, "Accessioned", Q())]
# The case list's choice of every stage before sign-out: the stages not registered as closed.
OPEN = "open"
OPEN_LABEL = "Open (before sign-out)"


def register_stage(code, label, reached, *, closed=False):
    """Add a stage after those registered so far (an app's AppConfig.ready()). Registering the same
    code again replaces it in place. `closed` marks a stage after which a case is no longer open
    (signed out): the Open choice and the dashboards' work in progress leave such cases out."""
    stage = Stage(code, label, reached, closed)
    for index, existing in enumerate(STAGES):
        if existing.code == code:
            STAGES[index] = stage
            return
    STAGES.append(stage)


def choices():
    return [(stage.code, stage.label) for stage in STAGES]


def open_codes():
    """The codes of the stages a case is open at, in order."""
    return [stage.code for stage in STAGES if not stage.closed]


def open_stages():
    return [stage for stage in STAGES if not stage.closed]


def label_of(code):
    return next((stage.label for stage in STAGES if stage.code == code), code)


def status_expression():
    """The SQL expression of a case's status: the last stage whose condition holds."""
    later = [When(stage.reached, then=Value(stage.code)) for stage in reversed(STAGES[1:])]
    from .models import Part

    recorded = Part.objects.filter(case_id=OuterRef("pk"))
    return Conditional(
        *later, When(Exists(recorded), then=Value(ACCESSIONED)), output_field=CharField()
    )


def with_status(queryset):
    return queryset.annotate(status=status_expression())


def status_of(user, case):
    """The status code of `case` (a Case or its id), read now."""
    from .selectors import readable_cases

    pk = getattr(case, "pk", case)
    return with_status(readable_cases(user).filter(pk=pk)).values_list("status", flat=True).get()
