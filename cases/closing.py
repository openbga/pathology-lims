"""Pages that work on a case refuse a closed one: the page side of cases.services' rule that a case
at a closed stage (cases.status: Signed out, and Cancelled once registered) takes no work.

`refuses_closed(view)` wraps a view whose first argument after the request is the case's id. It
reads the case's status in one reading first; a closed case's page, asked for or posted, is not
drawn: the person is sent to the case's page with a message that says the case is closed, and for
a post that the page was out of date and nothing was saved. A post that draws its page again gets
another closure check. By default this is a refusal. A view that redraws after saving sets
`response.vr_case_post_saved` so a later closure reports only the case status. Overview pages
show a closed case's work without offering any (`is_closed` on their reading).
"""

from functools import partial, wraps

from django.contrib import messages
from django.shortcuts import redirect

from core.concurrency import one_reading, reading_account

from .models import case_label
from .selectors import case_facts
from .status import is_closed

CLOSED_PAGE = "This case is closed: it is {status}, so it takes no more work."
CLOSED_POST = (
    "This case is closed: it is {status}, so the page you sent was out of date. Nothing was saved."
)


def closed_facts(request, pk, *, records=False):
    """The case's facts read now when it is closed, else None (a case the reader may not open
    included: the view answers it)."""
    with one_reading():
        facts = case_facts(reading_account(request), pk, records=records)
    return facts if facts is not None and is_closed(facts.status) else None


def _refused(request, facts, *, saved=False):
    text = CLOSED_POST if request.method == "POST" and not saved else CLOSED_PAGE
    label = case_label(facts.number, facts.is_demonstration)
    messages.error(request, f"{text.format(status=facts.status_label)} Case {label}.")
    return redirect("cases:detail", pk=facts.pk)


def refuses_closed(view=None, *, check_cancelled_on_redraw=False):
    """Optionally catch a cancellation during a POST redraw. Initial visits and ordinary
    work pages keep their existing scope, which excludes cancelled case records."""
    if view is None:
        return partial(refuses_closed, check_cancelled_on_redraw=check_cancelled_on_redraw)

    @wraps(view)
    def wrapper(request, pk, *args, **kwargs):
        facts = closed_facts(request, pk)
        if facts is not None:
            return _refused(request, facts)
        response = view(request, pk, *args, **kwargs)
        if request.method == "POST" and response.status_code == 200:
            facts = closed_facts(request, pk, records=check_cancelled_on_redraw)
            if facts is not None:
                saved = getattr(response, "vr_case_post_saved", False)
                return _refused(request, facts, saved=saved)
        return response

    return wrapper
