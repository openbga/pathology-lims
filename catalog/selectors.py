"""What the reference lists offer to the records that use them: accessioning (a case's type and
priority, a part's procedure and fixative), patients (their sex) and histology (the stains ordered
on blocks and slides, each made against a stain revision).

A retired record is not offered for a new record, but stays chosen on a record that already
names it, so saving that record's other details keeps it: pass it as `current`. Whether a record
chosen anew is active is decided again by the caller's service, which holds the chosen row FOR
SHARE under its own locks (catalog.services gives the lock order).
"""

from django.db.models import Q, Subquery

from .models import CaseType, Fixative, Priority, Procedure, SexValue, Stain
from .revisions import frozen, latest_revision


def _offered(model, current):
    condition = Q(is_active=True)
    if current is not None:
        condition |= Q(pk=getattr(current, "pk", current))
    return model.objects.filter(condition)


def offered_case_types(current=None):
    """Active case types by name, plus `current` (a CaseType or its id) when it is retired. A case
    number starts with the type's `prefix`."""
    return _offered(CaseType, current).order_by("name", "pk")


def offered_procedures(current=None):
    """Active procedures by name, plus `current` (a Procedure or its id) when it is retired."""
    return _offered(Procedure, current).order_by("name", "pk")


def offered_fixatives(current=None):
    """Active fixatives by name, plus `current` (a Fixative or its id) when it is retired."""
    return _offered(Fixative, current).order_by("name", "pk")


def offered_priorities(current=None):
    """Active priorities in the laboratory's order, plus `current` (a Priority or its id) when it
    is retired."""
    return _offered(Priority, current).order_by("position", "name", "pk")


def offered_sex_values(current=None):
    """Active sex values in the laboratory's order, plus `current` (a SexValue or its id) when it
    is retired."""
    return _offered(SexValue, current).order_by("position", "name", "pk")


def default_priority():
    """The priority a new case starts with, or None when the laboratory has marked none. The
    marked priority is always active (a database check)."""
    return Priority.objects.filter(is_default=True).first()


def ahead_of_default(path="priority"):
    """On a queryset whose rows reach a priority by `path` (an ORM path, "priority" on Case): the
    rows whose priority comes before the default priority in the laboratory's order (a lower
    position). Worked out in the query from the default as it is marked, so a count and the list
    it opens read the same default. None of them while no priority is the default."""
    default = Priority.objects.filter(is_default=True).values("position")[:1]
    return Q(**{f"{path}__position__lt": Subquery(default)})


def unknown_sex_value():
    """The sex value that means "not known or not stated", or None when the laboratory has marked
    none. The marked value is always active (a database check)."""
    return SexValue.objects.filter(means_unknown=True).first()


def offered_stains(current=None, kind=None):
    """Active stains by name, plus `current` (a Stain or its id) when it is retired; only those
    of `kind` (a StainKind value) when given."""
    queryset = _offered(Stain, current)
    if kind is not None:
        queryset = queryset.filter(kind=kind)
    return queryset.order_by("name", "pk")


def default_stain():
    """The stain ordered on a new block, or None when the laboratory has marked none. The marked
    stain is always active (a database check)."""
    return Stain.objects.filter(is_default=True).first()


def current_revision(stain):
    """The revision a slide or an order made now is made against: the stain's newest (a Stain or
    its id). Read it after holding the stain row FOR SHARE, so a change of the stain under way is
    waited for and its revision seen. Store the revision, never the stain alone."""
    return latest_revision(stain)


def stain_as_frozen(revision):
    """What `revision` (a StainRevision) froze, as catalog.revisions.FrozenStain: the code, name,
    kind, control slide and note a slide or an order shows."""
    return frozen(revision)
