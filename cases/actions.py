"""Links from an accessioned case to work offered by other installed apps."""

from django.urls import reverse

_actions = {}


def register_case_action(route, label, *, visible_to):
    """Register a named URL taking the case id, with a predicate (user, CaseFacts)."""
    _actions[route] = (label, visible_to)


def case_actions(user, facts):
    """Links available for this reader and case. Each destination checks its own permissions. A
    cancelled case offers none: its work pages answer as missing
    (cases.selectors.readable_cases)."""
    from .status import CANCELLED

    if facts.status == CANCELLED:
        return []
    return [
        (label, reverse(route, args=[facts.pk]))
        for route, (label, visible_to) in _actions.items()
        if visible_to(user, facts)
    ]
