"""Inputs for consultation receipts, preliminary results and correlations."""

from django import forms

from core.forms import StaffChoiceField
from core.lookups import RemoteSelect, role_holders, staff_label
from reports import observation_time
from reports.call_forms import OMIT_IDENTIFIERS, call_time
from reports.call_models import CallMethod
from reports.delivery_forms import ReviewedForm

from .models import PRELIMINARY_LIMIT, REASON_LIMIT, Kind, Outcome


def _choice(prompt, values):
    return [("", prompt), *values]


def _yes_no(value):
    return value == "yes"


class ReasonForm(ReviewedForm):
    reason = forms.CharField(
        label="Reason",
        max_length=REASON_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text=f"Kept as written in the history. {OMIT_IDENTIFIERS}",
    )

    def __init__(self, *args, review, **kwargs):
        super().__init__(*args, initial={"seen": review.seen}, **kwargs)


class ReceiverField(StaffChoiceField):
    def label_from_instance(self, user):
        return staff_label(user)


class ReceiptForm(ReasonForm):
    part_id = forms.TypedChoiceField(label="Specimen part", coerce=int)
    kind = forms.ChoiceField(
        label="Consultation type", choices=_choice("Choose a type", Kind.choices)
    )
    received_at = observation_time.time_field(
        label="Received at",
        help_text="Enter the actual receipt time on the laboratory clock, including seconds.",
    )
    occurrence = forms.ChoiceField(
        label="Which occurrence?",
        help_text="The clock showed this time twice. Choose when the specimen was received.",
    )
    received_by_id = ReceiverField(
        label="Received by",
        queryset=role_holders(),
        empty_label="Choose the person who received it",
        widget=RemoteSelect("role-holders"),
        help_text="Choose who received the specimen. The history also names the recorder.",
    )
    field_order = ("part_id", "kind", "received_at", "occurrence", "received_by_id", "reason")

    def __init__(self, *args, review, **kwargs):
        super().__init__(*args, review=review, **kwargs)
        self.prior = review.entry["receipt"] if review.entry else None
        if self.prior:
            del self.fields["part_id"]
            self.initial.update(
                {key: self.prior[key] for key in ("kind", "received_at", "received_by_id")}
            )
        else:
            del self.fields["reason"]
            self.fields["part_id"].choices = _choice(
                "Choose a part", ((part["pk"], part["designator"]) for part in review.parts)
            )
        observation_time.clock_choice(self, "received_at")

    def clean(self):
        data = super().clean()
        prior_time = self.prior["received_at"] if self.prior else None
        if received_by := data.get("received_by_id"):
            data["received_by_id"] = received_by.pk
        observation_time.exact_time(data, "received_at", prior_time)
        data.pop("occurrence", None)
        return data


def _call_option(call):
    occurred = call_time(call["occurred_at"])["label"]
    read_back = "Yes" if call["read_back"] else "No"
    return (
        f"Communication {call['sequence']} · {occurred} · "
        f"{call['speaker_name']} to {call['recipient_name']} · "
        f"{CallMethod(call['method']).label} · Read back {read_back}"
    )


class ResultForm(ReasonForm):
    preliminary = forms.CharField(
        label="Preliminary diagnosis",
        max_length=PRELIMINARY_LIMIT,
        widget=forms.Textarea(attrs={"rows": 5, "autocomplete": "off"}),
        help_text=OMIT_IDENTIFIERS,
    )
    deferred = forms.TypedChoiceField(
        label="Was the preliminary diagnosis deferred?",
        choices=_choice("Choose an answer", (("yes", "Yes"), ("no", "No"))),
        coerce=_yes_no,
    )
    call_id = forms.TypedChoiceField(
        label="Communication",
        coerce=int,
        help_text="Choose the exact recorded exchange for this preliminary diagnosis.",
    )
    block_ids = forms.TypedMultipleChoiceField(
        label="Blocks",
        required=False,
        coerce=int,
        help_text="Select the blocks that were reported.",
    )
    slide_ids = forms.TypedMultipleChoiceField(
        label="Slides",
        required=False,
        coerce=int,
        help_text="Select the slides that were reported.",
    )
    field_order = ("preliminary", "deferred", "call_id", "block_ids", "slide_ids", "reason")

    def __init__(self, *args, review, **kwargs):
        super().__init__(*args, review=review, **kwargs)
        prior = review.entry["result"]
        if prior:
            self.initial["preliminary"] = prior["preliminary"]
            self.initial["deferred"] = "yes" if prior["deferred"] else "no"
            if prior["call_current"] and prior["receipt_id"] == review.entry["receipt"]["pk"]:
                self.initial["call_id"] = prior["call_id"]
        else:
            del self.fields["reason"]
        self.fields["call_id"].choices = _choice(
            "Choose a communication", ((call["pk"], _call_option(call)) for call in review.calls)
        )
        kind = review.entry["receipt"]["kind"]
        if kind == Kind.FROZEN:
            self._materials("block", review.blocks, prior)
        else:
            del self.fields["block_ids"]
        if kind in (Kind.FROZEN, Kind.TOUCH):
            self._materials("slide", review.slides, prior)
        else:
            del self.fields["slide_ids"]

    def _materials(self, kind, options, prior):
        key = f"{kind}_id"
        statuses = (
            {link[key]: link["status"] for link in prior["materials"] if link[key] is not None}
            if prior
            else {}
        )
        self.initial[f"{key}s"] = list(statuses)
        self.fields[f"{key}s"].choices = [
            (
                item["pk"],
                f"{item['identifier']} ({statuses[item['pk']]})"
                if item["pk"] in statuses and statuses[item["pk"]] != "Active"
                else item["identifier"],
            )
            for item in options
        ]


class CorrelationForm(ReasonForm):
    outcome = forms.ChoiceField(label="Correlation outcome")
    field_order = ("outcome", "reason")

    def __init__(self, *args, review, **kwargs):
        super().__init__(*args, review=review, **kwargs)
        if not review.entry["correlation"]:
            del self.fields["reason"]
        outcomes = (
            Outcome.choices if review.diagnosis else [(Outcome.DEFERRED, Outcome.DEFERRED.label)]
        )
        self.fields["outcome"].choices = _choice("Choose an outcome", outcomes)
