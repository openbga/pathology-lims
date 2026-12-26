"""Pages that work on a case refuse a closed one: the page side of cases.services' rule that a case
at a closed stage (cases.status: Signed out, and Cancelled once registered) takes no work.

`refuses_closed(view)` wraps a view whose first argument after the request is the case's id. It
reads the case's status in one reading first; a closed case's page, asked for or posted, is not
drawn: the person is sent to the case's page with a message that says the case is closed, and for
a post that the page was out of date and nothing was saved. Posts that redraw the page get a
second check. A view that saves and redraws or redirects back to work sets
`response.vr_case_post_saved` to check again and report only the case status. Overview pages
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
        facts = case_facts(reading_account(request), pk, records=records, clinical=True)
    return facts if facts is not None and is_closed(facts.status) else None


def redirect_if_closed(request, pk, *, records=False, saved=False):
    facts = closed_facts(request, pk, records=records)
    if facts is None:
        return None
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
        refusal = redirect_if_closed(request, pk)
        if refusal is not None:
            return refusal
        response = view(request, pk, *args, **kwargs)
        saved = getattr(response, "vr_case_post_saved", False)
        if request.method == "POST" and (response.status_code == 200 or saved):
            refusal = redirect_if_closed(
                request, pk, records=check_cancelled_on_redraw, saved=saved
            )
            if refusal is not None:
                return refusal
        return response

    return wrapper
