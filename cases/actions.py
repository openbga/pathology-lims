"""Links from an accessioned case to work offered by other installed apps, and their panels on the
case's page."""

from django.urls import reverse

_actions = {}


def register_case_action(route, label, *, visible_to, clinical=False):
    """Register a named URL taking the case id, with a predicate (user, CaseFacts). A clinical
    case offers it only with `clinical`: the tissue and diagnosis pages do not open for one
    (cases.selectors.case_facts)."""
    _actions[route] = (label, visible_to, clinical)


def case_actions(user, facts):
    """Links available for this reader and case. Each destination checks its own permissions. A
    cancelled case offers none: its work pages answer as missing
    (cases.selectors.readable_cases)."""
    from .status import CANCELLED

    if facts.status == CANCELLED:
        return []
    return [
        (label, reverse(route, args=[facts.pk]))
        for route, (label, visible_to, clinical) in _actions.items()
        if (clinical or not facts.clinical_workflow) and visible_to(user, facts)
    ]


_panels = []


def register_case_panel(template, read):
    """Register a panel of another app on a case's page: `read(user, facts)`, called in the page's
    reading, returns what the panel shows (passed to `template` as `panel`), or None to leave it
    out. `read` decides who may see it, as the app's own pages do. Registering the same template
    again replaces it in place (an app's ready() may run more than once), so a panel and its
    heading's id appear once."""
    for index, (registered, _read) in enumerate(_panels):
        if registered == template:
            _panels[index] = (template, read)
            return
    _panels.append((template, read))


def case_panels(user, facts):
    """The registered panels this reader sees on the case's page: [{"template", "panel"}]."""
    shown = []
    for template, read in _panels:
        panel = read(user, facts)
        if panel is not None:
            shown.append({"template": template, "panel": panel})
    return shown
