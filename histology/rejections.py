"""Rejected slides: the list under Staining and checking (histology.rejected_views) and the
supervisor's Slides rejected figure (histology.dashboard), from one selector and one filter spec,
so the figure's numerator and the list it opens count the same slides (dashboard rule 3,
docs/roadmap.md).

Who reads them. Supervisors and histotechnologists (READ_ROLES; an administrator does their
work), among the cases they may read (cases.selectors.readable_cases). Every other role and every
portal account is refused.

Days. Every date here is a laboratory date (cases.days): a day starts at midnight in the
laboratory's zone, whatever zone the request runs in. The list's Rejected from / Rejected to and
the figure's periods are worked out by the same helper (rejected_on_days), so a link from the
figure opens exactly the slides it counted.

What the list shows: case numbers, slide identifiers, stains, who rejected a slide, when and why.
The reason is narrative: shown on the list, never on a dashboard. No patient.
"""

import datetime

from django import forms
from django.db.models import Count, Q
from django.urls import reverse
from django.utils.http import urlencode

from accounts.roles import require_role
from cases.days import laboratory_date, laboratory_zone
from cases.selectors import readable_cases
from core.forms import SearchFilter
from stain_runs.selectors import controls_for_slides

from .models import Slide, SlideKind, slide_code
from .selectors import _person, _stain_text, control_links

READ_ROLES = ("supervisor", "histotechnologist")
STAINED, UNSTAINED, NO_REQUEST = "stained", "unstained", "no_request"
LEAVE_OUT = "leave_out"
PERIOD_DAYS = 28
DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


def require_reader(user):
    require_role(user, *READ_ROLES)


# --- The records --------------------------------------------------------------------------------


def rejected_slides(user):
    """The rejected slides of the cases `user` may read, as Slide rows: the list's records, before
    its filters (the figure counts these through the same conditions)."""
    return Slide.objects.filter(part__case__in=readable_cases(user), rejected_at__isnull=False)


def rejected_rows(user):
    """The same slides with what a row of the list shows (present_rows shapes them)."""
    return rejected_slides(user).values(
        "pk",
        "number",
        "kind",
        "rejected_at",
        "rejected_reason",
        "to_cut_again",
        "part__case_id",
        "part__case__number",
        "part__case__is_demonstration",
        "part__designator",
        "block__number",
        "stain_revision__data",
        "rejected_by__first_name",
        "rejected_by__last_name",
        "rejected_by__username",
        "replacement__number",
        "replacement__block__number",
        part_rejected=Q(part__rejection__isnull=False),
    )


def _cut_again(row):
    if row["replacement__number"] is not None:
        code = slide_code(
            row["part__designator"], row["replacement__block__number"], row["replacement__number"]
        )
        return f"Cut again as {code}"
    if row["part_rejected"] and row["to_cut_again"]:
        return "Recut stopped after part rejection"
    return "Not cut again yet" if row["to_cut_again"] else "Not to be cut again"


def present_rows(rows, *, reader):
    """The page's rows as the template gets them: no model instance, nothing of the patient."""
    from core.dashboards import laboratory_time

    controls = controls_for_slides(reader, Slide.objects.filter(pk__in=[row["pk"] for row in rows]))
    run_ids = control_links(reader, controls.values())["control_run_ids"]
    return [
        {
            "pk": row["pk"],
            "control": controls.get(row["pk"]),
            "control_run_ids": run_ids,
            "case_pk": row["part__case_id"],
            "case_number": row["part__case__number"],
            "case_is_demonstration": row["part__case__is_demonstration"],
            "code": slide_code(row["part__designator"], row["block__number"], row["number"]),
            "stain": _stain_text(row["stain_revision__data"])
            or ("No local request" if row["kind"] == SlideKind.RECEIVED else "Unstained slide"),
            "kind_label": SlideKind(row["kind"]).label,
            "rejected_at": row["rejected_at"],
            "rejected_text": laboratory_time(row["rejected_at"]),
            "rejected_by": _person(
                row["rejected_by__first_name"],
                row["rejected_by__last_name"],
                row["rejected_by__username"],
            ),
            "reason": row["rejected_reason"],
            "cut_again": _cut_again(row),
        }
        for row in rows
    ]


# --- The filters --------------------------------------------------------------------------------


class RejectedFilter(SearchFilter):
    date_ranges = ("rejected",)

    rejected_from = forms.DateField(required=False, label="Rejected from", widget=DATE)
    rejected_to = forms.DateField(required=False, label="Rejected to", widget=DATE)
    kind = forms.ChoiceField(
        label="Kind",
        required=False,
        choices=(
            ("", "Any kind"),
            (STAINED, "Stained slides"),
            (UNSTAINED, "Unstained slides"),
            (NO_REQUEST, "Received without a local stain request"),
        ),
    )
    demonstration = forms.ChoiceField(
        label="Demonstration records",
        required=False,
        choices=(
            ("", "Include demonstration records"),
            (LEAVE_OUT, "Leave out demonstration records"),
        ),
    )


def day_start(day):
    """The instant a laboratory date begins: its midnight in the laboratory's zone."""
    return datetime.datetime.combine(day, datetime.time(), tzinfo=laboratory_zone())


def on_days(field, first=None, last=None):
    """On Slide: `field` falls on the laboratory dates `first` to `last`, both included (either
    may be None for no bound). The earliest and latest dates a form takes mean no bound."""
    condition = Q()
    if first is not None and first != datetime.date.min:
        condition &= Q(**{f"{field}__gte": day_start(first)})
    if last is not None and last != datetime.date.max:
        condition &= Q(**{f"{field}__lt": day_start(last + datetime.timedelta(days=1))})
    return condition


def rejected_on_days(first=None, last=None):
    return on_days("rejected_at", first, last)


def checked_on_days(first=None, last=None):
    return on_days("checked_at", first, last)


def stained_kinds():
    """Slides with an actual local request, even if rejected before staining."""
    return Q(stain_revision__isnull=False)


def not_demonstration():
    return Q(part__case__is_demonstration=False)


def _refine(queryset, cleaned):
    text = (cleaned.get("q") or "").strip()
    if text:
        queryset = queryset.filter(part__case__number__icontains=text)
    queryset = queryset.filter(
        rejected_on_days(cleaned.get("rejected_from"), cleaned.get("rejected_to"))
    )
    if cleaned.get("kind") == STAINED:
        queryset = queryset.filter(stained_kinds())
    elif cleaned.get("kind") == UNSTAINED:
        queryset = queryset.filter(kind=SlideKind.UNSTAINED)
    elif cleaned.get("kind") == NO_REQUEST:
        queryset = queryset.filter(kind=SlideKind.RECEIVED, stain_revision=None)
    if cleaned.get("demonstration") == LEAVE_OUT:
        queryset = queryset.filter(not_demonstration())
    return queryset


# The keyword arguments core.lists.list_response and core.lists.filtered_rows both take.
REJECTED_FILTERS = {
    "form_class": RejectedFilter,
    "search_fields": (),  # in _refine: the case number
    "filter_fields": {},
    "refine": _refine,
}


# --- The supervisor's figure --------------------------------------------------------------------


def periods(now):
    """((first, last), (previous first, previous last)): the last PERIOD_DAYS laboratory days,
    today included, and the PERIOD_DAYS before them."""
    last = laboratory_date(now)
    first = last - datetime.timedelta(days=PERIOD_DAYS - 1)
    previous_last = first - datetime.timedelta(days=1)
    previous_first = previous_last - datetime.timedelta(days=PERIOD_DAYS - 1)
    return (first, last), (previous_first, previous_last)


def list_url(first, last, *, sealed):
    """The Rejected slides list with the figure's numerator for these days: stained slides, and
    outside the sealed demonstration no demonstration record."""
    params = {"rejected_from": first.isoformat(), "rejected_to": last.isoformat(), "kind": STAINED}
    if not sealed:
        params["demonstration"] = LEAVE_OUT
    return f"{reverse('histology:rejected')}?{urlencode(params)}"


def _period_words(last):
    return f"{PERIOD_DAYS} days to {last.isoformat()}"


def slides_rejected(reading):
    """The Slides rejected figure's numbers (core.dashboards RATE): one aggregate of conditional
    counts over the slides checked or rejected in either period, after the demonstration check."""
    from core import demo

    sealed = reading.lab is not None and demo.is_sealed(reading.lab)
    (first, last), (previous_first, previous_last) = periods(reading.now)
    # Cases cannot be cancelled in this product yet, so no slide belongs to a cancelled case.
    # When cancelling a case is built ("Correct, move or cancel a case"), its condition joins
    # these exclusions and the list's filter, so the figure and its list keep counting alike.
    counted = Slide.objects.filter(part__case__in=readable_cases(reading.reader)).filter(
        stained_kinds()
    )
    if not sealed:
        counted = counted.filter(not_demonstration())
    rejected, checked = rejected_on_days, checked_on_days
    totals = counted.filter(
        rejected(previous_first, last) | checked(previous_first, last)
    ).aggregate(
        count=Count("pk", filter=rejected(first, last)),
        denominator=Count("pk", filter=rejected(first, last) | checked(first, last)),
        previous=Count("pk", filter=rejected(previous_first, previous_last)),
        previous_denominator=Count(
            "pk",
            filter=rejected(previous_first, previous_last) | checked(previous_first, previous_last),
        ),
    )
    return {
        **totals,
        "period": _period_words(last),
        "previous_period": _period_words(previous_last),
        "numerator_label": "Rejected",
        "denominator_label": "Checked or rejected",
        "url": list_url(first, last, sealed=sealed),
        "previous_url": list_url(previous_first, previous_last, sealed=sealed),
    }


SLIDES_REJECTED_DEFINITION = (
    f"Slides rejected in the last {PERIOD_DAYS} laboratory days (today and the "
    f"{PERIOD_DAYS - 1} days before, by when each slide was rejected) as a share of the slides "
    "checked or rejected in those days (by when each was checked or rejected; a slide both checked "
    f"and rejected in them counts once), beside the {PERIOD_DAYS} days before. Days are calendar "
    "days in the laboratory's time zone. Slides received without a local stain request are "
    "excluded. Unstained slides are left out, and so are demonstration "
    "records unless this is the sealed demonstration database, and slides of cancelled cases are "
    "left out. The laboratory interprets this figure; it makes no compliance "
    "claim."
)
