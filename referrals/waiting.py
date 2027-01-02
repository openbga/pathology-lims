"""Send-outs that wait for the other laboratory's report, and which of them are late.

A send-out waits while its request is open, its case is not cancelled, its latest original is
missing or withdrawn and nobody has stopped the wait for that withdrawal (referrals.stopping). It is
late once more calendar days than the laboratory's limit
(core.lab_profile.save_send_out_report_limit) have passed since its date sent as last corrected, by
the laboratory's calendar. All of it is worked out when read, for the list, the send-out's page and
the dashboard figure alike. Nothing here reads the patient, the outside report's number or its PDF.
"""

from dataclasses import dataclass
from datetime import date, datetime
from functools import partial

from django import forms
from django.db.models import (
    Case,
    CharField,
    Count,
    DurationField,
    Exists,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    TextChoices,
    Value,
    When,
)
from django.db.models.functions import Cast, Coalesce, Concat

from attachments.services import may_withdraw
from cases.days import delay_cutoff, laboratory_date
from cases.selectors import case_records
from catalog.selectors import ahead_of_default
from core.forms import SearchFilter
from core.signoffs import name_of

from . import dispatch_evidence as evidence
from .dispatch_models import NUMBER_WORD
from .dispatch_selectors import _case, _context, outstanding
from .models import DispatchAction, DispatchRevision, Laboratory, Source, WaitStop

PAST_LIMIT = {"limit": "over"}
PRIORITY = "dispatch__case__priority"
STOP = "wait_stop"
_EPOCH = Value(date(2000, 1, 1))


class ReportState(TextChoices):
    WAITING = "waiting", "Waiting"
    RECEIVED = "received", "Received"
    CLOSED = "closed", "No longer expected"


def _with_state(revisions):
    """The latest revision of each send-out among `revisions`, with its report state. The latest
    original alone decides: an earlier one never becomes current again."""
    later = DispatchRevision.objects.filter(
        dispatch_id=OuterRef("dispatch_id"), sequence__gt=OuterRef("sequence")
    )
    latest = Source.objects.filter(dispatch_id=OuterRef("dispatch_id")).order_by("-sequence")
    return revisions.filter(~Exists(later)).annotate(
        original_pk=Subquery(latest.values("pk")[:1]),
        withdrawal_pk=Subquery(latest.values("withdrawal__pk")[:1]),
        stop_pk=Subquery(latest.values("withdrawal__wait_stop__pk")[:1]),
        report_state=Case(
            When(original_pk__isnull=False, withdrawal_pk=None, then=Value(ReportState.RECEIVED)),
            When(
                Q(action__in=(DispatchAction.CANCELLED, DispatchAction.VOIDED))
                | Q(dispatch__case__cancelled_at__isnull=False)
                | Q(stop_pk__isnull=False),
                then=Value(ReportState.CLOSED),
            ),
            default=Value(ReportState.WAITING),
            output_field=CharField(),
        ),
    )


def send_outs(reader):
    """Every send-out of the cases `reader` may open, as its latest revision: with its number, its
    report state, the items still out and the list's default order (`first` and `turn`: the
    waiting ones by the earliest date sent, then the others by the latest)."""
    waits = Q(report_state=ReportState.WAITING)
    out = (
        outstanding()
        .filter(dispatch_id=OuterRef("dispatch_id"))
        .order_by()
        .values("dispatch_id")
        .annotate(items=Count("pk"))
        .values("items")
    )
    return _with_state(
        DispatchRevision.objects.filter(dispatch__case__in=case_records(reader))
    ).annotate(
        number=Concat(
            "dispatch__case__number",
            Value(NUMBER_WORD),
            Cast("dispatch__sequence", CharField()),
            output_field=CharField(),
        ),
        out_count=Coalesce(Subquery(out, output_field=IntegerField()), 0),
        first=Case(When(waits, then=Value(0)), default=Value(1), output_field=IntegerField()),
        turn=Case(
            When(waits, then=F("sent_on") - _EPOCH),
            default=_EPOCH - F("sent_on"),
            output_field=DurationField(),
        ),
    )


def sent_cutoff(now, lab):
    """Only send-outs sent on a date before this one are late; None while no limit is set."""
    days = getattr(lab, "send_out_report_limit_days", None)
    return delay_cutoff(laboratory_date(now), days) if days is not None else None


class SendOutFilter(SearchFilter):
    report = forms.ChoiceField(
        label="Report", required=False, choices=(("", "Any report state"), *ReportState.choices)
    )
    limit = forms.ChoiceField(
        label="Time waited",
        required=False,
        choices=(("", "Any"), ("over", "Past the limit")),
    )
    out = forms.ChoiceField(
        label="Material",
        required=False,
        choices=(("", "Any material"), ("some", "Items still out"), ("none", "No items out")),
    )
    destination = forms.ModelChoiceField(
        queryset=Laboratory.objects.all(),
        required=False,
        empty_label="Any laboratory",
        label="Referral laboratory",
    )
    sent_from = forms.DateField(
        label="Sent from", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    sent_to = forms.DateField(
        label="Sent to", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    ahead = forms.ChoiceField(
        label="Priority order",
        required=False,
        choices=(("", "Any priority order"), ("yes", "Ahead of the default priority")),
    )
    date_ranges = ("sent",)

    def __init__(self, *args, cutoff, **kwargs):
        super().__init__(*args, **kwargs)
        self.cutoff = cutoff

    def clean_limit(self):
        value = self.cleaned_data["limit"]
        if value and self.cutoff is None:
            raise forms.ValidationError("The laboratory has not set a limit for send-out reports.")
        return value


def send_out_filters(cutoff):
    """The filters of the list, which the dashboard figure applies too."""

    def refine(rows, cleaned):
        if cleaned.get("limit"):
            rows = rows.filter(report_state=ReportState.WAITING, sent_on__lt=cutoff)
        if cleaned.get("out"):
            rows = rows.filter(**{"out_count__gt" if cleaned["out"] == "some" else "out_count": 0})
        if cleaned.get("sent_from"):
            rows = rows.filter(sent_on__gte=cleaned["sent_from"])
        if cleaned.get("sent_to"):
            rows = rows.filter(sent_on__lte=cleaned["sent_to"])
        if cleaned.get("ahead"):
            rows = rows.filter(ahead_of_default(PRIORITY))
        return rows

    return {
        "form_class": partial(SendOutFilter, cutoff=cutoff),
        "search_fields": ("number", "test"),
        "filter_fields": {
            "report": "report_state",
            "destination": "dispatch__laboratory_revision__laboratory",
        },
        "refine": refine,
    }


@dataclass(frozen=True)
class Report:
    """What the list and the send-out's page say about the report of one send-out."""

    state: ReportState
    withdrawn: bool  # it waits because the latest original was withdrawn
    days: int | None  # days waited since the date sent, None when it does not wait
    late: bool


def report_of(row, now, cutoff):
    """`row` names report_state, withdrawal_pk and sent_on."""
    state = ReportState(row["report_state"])
    waits = state == ReportState.WAITING
    return Report(
        state,
        waits and row["withdrawal_pk"] is not None,
        (laboratory_date(now) - row["sent_on"]).days if waits else None,
        waits and cutoff is not None and row["sent_on"] < cutoff,
    )


@dataclass(frozen=True)
class Stop:
    original: int  # the sequence of the withdrawn original
    actor: str
    recorded_at: datetime
    reason: str


@dataclass(frozen=True)
class Wait:
    report: Report
    stops: tuple[Stop, ...]
    stop_token: str


def _current(dispatch_id):
    """The latest revision of one send-out with its report state. The caller has scoped the
    send-out to a case the reader may open."""
    return (
        _with_state(DispatchRevision.objects.filter(dispatch_id=dispatch_id))
        .values("pk", "report_state", "withdrawal_pk", "sent_on")
        .get()
    )


def stoppable(case, dispatch_id):
    """The withdrawal this send-out waits after, or None when it does not wait for one, and the
    digest of what stopping that wait rests on. `case` is the row dispatch_selectors._case read."""
    row = _current(dispatch_id)
    withdrawal = row["withdrawal_pk"] if row["report_state"] == ReportState.WAITING else None
    return withdrawal, evidence.digest(STOP, _context(case), row["pk"], withdrawal)


def wait_of(user, case_id, dispatch_id, now, lab):
    """The report state, the recorded stops and, for who may stop the wait, its token. The page
    has read this send-out from a case `user` may open (dispatch_selectors.detail)."""
    report = report_of(_current(dispatch_id), now, sent_cutoff(now, lab))
    stops = (
        WaitStop.objects.filter(withdrawal__source__dispatch_id=dispatch_id)
        .select_related("actor", "withdrawal__source")
        .order_by("recorded_at", "pk")
    )
    token = ""
    if report.withdrawn and may_withdraw(user):
        _, reading = stoppable(_case(user, case_id), dispatch_id)
        token = evidence.issue(user, STOP, case_id, reading, dispatch_id=dispatch_id)
    return Wait(
        report,
        tuple(
            Stop(s.withdrawal.source.sequence, name_of(s.actor), s.recorded_at, s.reason)
            for s in stops
        ),
        token,
    )
