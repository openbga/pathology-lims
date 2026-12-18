"""Access review, Assistants: the append-only assistant activity (assistants.models.Activity),
with the workspace's filters. Each entry holds the time, the request ID, what happened and its
outcome and, where known, the account, the assistant and the connection; never the content of a
request or of an answer, and never a case or a patient. Reviewers hold Can review access records
(access_review.permissions); each page is recorded as a workspace visit."""

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.views.decorators.http import require_safe

from assistants.models import Activity
from core.concurrency import one_reading
from core.lists import list_response
from histology.rejections import on_days

from .forms import DATE, PersonField, ReviewFilter
from .views import _reader, _scope, _visit

COLUMNS = {"time": "occurred_at"}


class AssistantFilter(ReviewFilter):
    person = PersonField()
    action = forms.ChoiceField(
        label="Event", choices=[("", "Any event"), *Activity.Action.choices], required=False
    )
    outcome = forms.ChoiceField(
        label="Outcome", choices=[("", "Any outcome"), *Activity.Outcome.choices], required=False
    )
    date_from = forms.DateField(widget=DATE, label="From", required=False)
    date_to = forms.DateField(widget=DATE, label="Through", required=False)


@transaction.non_atomic_requests
@login_required
@require_safe
def assistants(request):
    with one_reading():
        _reader(request)

        def page_of(cleaned, grid):
            rows = Activity.objects.select_related("account", "actor").order_by()
            if cleaned is None:
                rows = rows.none()
                scope = {"invalid": True}
            else:
                rows = rows.filter(on_days("occurred_at", cleaned["date_from"], cleaned["date_to"]))
                if person := cleaned["person"]:
                    rows = rows.filter(account_id=person.pk)
                if cleaned["action"]:
                    rows = rows.filter(action=cleaned["action"])
                if cleaned["outcome"]:
                    rows = rows.filter(outcome=cleaned["outcome"])
                scope = _scope(cleaned, grid, "assistants", None)
            page = grid.page(rows, COLUMNS)
            if cleaned is not None:
                scope["page"] = page.number
            _visit(request, scope, len(page))
            return page

        return list_response(
            request,
            page_of=page_of,
            title="Assistant activity",
            template="access_review/assistants.html",
            form_class=AssistantFilter,
            columns=COLUMNS,
            default_sort="-time",
            inline=("person", "action", "outcome", "date_from", "date_to"),
        )
