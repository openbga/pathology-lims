"""Inputs for consultation receipts, preliminary results and correlations."""

from dataclasses import replace

from django import forms
from django.core.paginator import Paginator
from django.db.models import Q

from core.forms import StaffChoiceField
from core.ids import whole_number
from core.lookups import LOOKUPS, RemoteSelect, register, role_holders, staff_label
from reports import observation_time
from reports.call_forms import OMIT_IDENTIFIERS, call_time
from reports.call_models import CallMethod
from reports.delivery_forms import CheckboxInput, ReviewedForm

from . import services
from .models import PRELIMINARY_LIMIT, REASON_LIMIT, Kind, Outcome

RECEIVER_LOOKUP = LOOKUPS["role-holders"]


def _replacements(request):
    # Tom Select updates a preloaded option when a search returns the same id.
    # Leave the recorded name alone, even if the account now has a different name.
    roster = RECEIVER_LOOKUP.queryset(request)
    recorded = whole_number(request.POST.get("recorded"))
    if not recorded or recorded > 2**63 - 1:
        return roster.none()
    return roster.exclude(pk=recorded)


REPLACEMENT_LOOKUP = register(
    replace(
        RECEIVER_LOOKUP,
        name="consultation-replacements",
        queryset=_replacements,
        post_search=True,
    )
)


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


class ReceiverSelect(RemoteSelect):
    """Keep the recorded option available even when paging with another selection."""

    receivers = ()

    def optgroups(self, name, value, attrs=None):
        groups = super().optgroups(name, value, attrs)
        options = groups[0][1]
        shown = {str(option["value"]) for option in options}
        recorded = self.choices.field.recorded
        if recorded and str(recorded[0]) not in shown:
            options.append(self.create_option(name, *recorded, False, len(options)))
            shown.add(str(recorded[0]))
        for receiver in self.receivers:
            if str(receiver.pk) not in shown:
                options.append(
                    self.create_option(
                        name, receiver.pk, staff_label(receiver), False, len(options)
                    )
                )
        return groups


class ReceiverField(StaffChoiceField):
    recorded = None

    def keep_recorded(self, receipt):
        pk = receipt["received_by_id"]
        self.recorded = (pk, f"{receipt['received_by_name']} (recorded receiver)")
        self.widget.lookup = REPLACEMENT_LOOKUP.name
        self.widget.lookup_body = {"recorded": str(pk)}
        self.queryset = self.queryset.model.objects.filter(
            Q(pk=pk) | Q(pk__in=self.queryset.values("pk"))
        ).only("username", "first_name", "last_name")
        self.help_text = "Keep the recorded receiver or choose another active staff member."

    def label_from_instance(self, user):
        if self.recorded and user.pk == self.recorded[0]:
            return self.recorded[1]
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
        widget=ReceiverSelect(RECEIVER_LOOKUP.name),
        help_text="Choose who received the specimen. The history also names the recorder.",
        error_messages={"invalid_choice": "Choose an active laboratory staff member."},
    )
    receiver_choice_page = forms.CharField(required=False, widget=forms.HiddenInput)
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
        receiver_field = self.fields["received_by_id"]
        roster = receiver_field.queryset.only("username", "first_name", "last_name")
        if self.prior:
            receiver_field.keep_recorded(self.prior)
            roster = roster.exclude(pk=self.prior["received_by_id"])
        pages = Paginator(roster.order_by(*RECEIVER_LOOKUP.ordering), RECEIVER_LOOKUP.page_size)
        page = self.data.get("receiver_page", self.data.get("receiver_choice_page", 1))
        self.receiver_page = pages.get_page(page)
        receiver_field.widget.receivers = self.receiver_page.object_list
        if self.is_bound:
            self.data = self.data.copy()
            self.data["receiver_choice_page"] = str(self.receiver_page.number)
        else:
            self.initial["receiver_choice_page"] = self.receiver_page.number

    def clean(self):
        data = super().clean()
        prior_time = self.prior["received_at"] if self.prior else None
        if received_by := data.get("received_by_id"):
            data["received_by_id"] = received_by.pk
        observation_time.exact_time(data, "received_at", prior_time)
        data.pop("occurrence", None)
        data.pop("receiver_choice_page", None)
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
        help_text="For a result that was not deferred, select the reported blocks and at least "
        "one eligible slide from each block.",
    )
    slide_ids = forms.TypedMultipleChoiceField(
        label="Slides",
        required=False,
        coerce=int,
        help_text="Select at least one eligible slide from each selected block. "
        "If the result was deferred, you can leave Blocks and Slides blank.",
    )
    remove_unavailable = forms.BooleanField(
        label="Remove these unavailable links from the corrected result",
        widget=CheckboxInput,
        error_messages={
            "required": "Confirm removal of the listed links or cancel this correction."
        },
    )
    field_order = (
        "preliminary",
        "deferred",
        "call_id",
        "block_ids",
        "slide_ids",
        "remove_unavailable",
        "reason",
    )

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
            if kind == Kind.TOUCH:
                self.fields["slide_ids"].help_text = (
                    "If the result was not deferred, select at least one eligible direct slide. "
                    "If the result was deferred, you can leave this blank."
                )
        else:
            del self.fields["slide_ids"]
        unavailable = services.unavailable_material(review)
        self.material_blocked = review.entry["rejected"] and bool(unavailable)
        if review.entry["rejected"] or not unavailable:
            del self.fields["remove_unavailable"]
        else:
            self.removals = tuple(unavailable)
            links = ", ".join(
                f"{'Block' if item['block_id'] else 'Slide'} {item['identifier']}"
                for item in unavailable.values()
            )
            self.fields["remove_unavailable"].help_text = (
                f"{links}. To keep these links, select Cancel. "
                "For a send-out, reopen the form after the material returns."
            )

    def clean_remove_unavailable(self):
        # Only an explicit check on this reading can supply the exact removal list.
        return self.removals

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
