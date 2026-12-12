"""The Rejected slides list, a tab of Staining and checking: every slide rejected in the cases the
reader may read, newest rejection first, with who rejected it, when and why, and whether it was
cut again. Supervisors and histotechnologists read it (histology.rejections.READ_ROLES; an
administrator does their work); every other role and every portal account is refused.

The filters are histology.rejections' (REJECTED_FILTERS), the same the supervisor's Slides
rejected figure counts through. No patient: the case number, the slide's identifier and stain.
"""

from functools import partial

from django.contrib.auth.decorators import login_required
from django.db import transaction

from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response

from .rejections import REJECTED_FILTERS, present_rows, rejected_rows, require_reader

COLUMNS = {
    "number": ("part__case__case_type__prefix", "part__case__year", "part__case__sequence"),
    "rejected": "rejected_at",
}


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def rejected_list(request):
    with one_reading():
        reader = reading_account(request)
        require_reader(reader)
        return list_response(
            request,
            queryset=rejected_rows(reader),
            columns=COLUMNS,
            default_sort="-rejected",
            template="histology/rejected_list.html",
            title="Rejected slides",
            placeholder="Case number",
            inline=("rejected_from", "rejected_to", "kind"),
            more=("demonstration",),
            present=partial(present_rows, reader=reader),
            extra=menu_reading(request, reader),
            **REJECTED_FILTERS,
        )
