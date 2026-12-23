"""Input and deliberate confirmation for stain-run records."""

from django import forms
from django.core.exceptions import ValidationError

from core.forms import SearchFilter, StyledForm
from core.lookups import RemoteSelectMultiple
from histology.forms import priority_order_field
from signout.forms import NarrativeField
from stations.forms import CheckForm, EvidenceForm

from .evidence import INVALID, selection
from .lookups import slide_label
from .models import LOT_NUMBER_MAX, NAME_MAX, REASON_MAX, REFERENCE_MAX, Reaction
from .selectors import available

RECORD_ID = forms.IntegerField(min_value=1, max_value=2**63 - 1)


class RunFilter(SearchFilter):
    state = forms.ChoiceField(
        label="Status",
        required=False,
        choices=[("", "All statuses"), ("open", "Open"), ("ended", "Ended")],
    )


class RepeatFilter(SearchFilter):
    ahead = priority_order_field()


class SlideChoice(forms.ModelMultipleChoiceField):
    def label_from_instance(self, slide):
        return slide_label(slide)

    def clean(self, value):
        if isinstance(value, (tuple, list)):
            value = [RECORD_ID.clean(key) for key in value]
            if len(value) != len(set(value)):
                raise ValidationError("Select each slide only once.")
        return super().clean(value)


class StartReviewForm(StyledForm, forms.Form):
    stainer = forms.CharField(max_length=NAME_MAX, help_text="Use the laboratory's stainer name.")

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["slide_ids"] = SlideChoice(
            queryset=available(user),
            label="Expected slides",
            help_text="Search by full identifier. Select slides with the same stain revision.",
            widget=RemoteSelectMultiple("stain-run-slides", attrs={"class": "form-select"}),
            error_messages={"invalid_choice": "Choose available slides on open cases."},
        )

    def clean_stainer(self):
        if len(self.data.getlist("stainer")) != 1:
            raise ValidationError("Enter one stainer name.")
        return self.cleaned_data["stainer"]

    def selection(self):
        if not self.is_valid():
            return None
        return {
            "stainer": self.cleaned_data["stainer"],
            "slide_ids": [slide.pk for slide in self.cleaned_data["slide_ids"]],
        }


class StartConfirmationForm(EvidenceForm):
    stainer = forms.CharField(max_length=NAME_MAX, widget=forms.HiddenInput)
    slide_ids = forms.Field(widget=forms.MultipleHiddenInput)
    fluorescent = forms.TypedChoiceField(
        label="Is this run fluorescent?",
        choices=[("", "Choose Yes or No"), ("yes", "Yes"), ("no", "No")],
        coerce={"yes": True, "no": False}.__getitem__,
        empty_value=None,
        required=False,
    )

    def __init__(self, *args, asks_fluorescent=None, **kwargs):
        super().__init__(*args, **kwargs)
        if asks_fluorescent is False:
            del self.fields["fluorescent"]
        elif asks_fluorescent:
            self.fields["fluorescent"].required = True

    def clean_stainer(self):
        if len(self.data.getlist("stainer")) != 1:
            raise ValidationError(INVALID)
        return self.cleaned_data["stainer"]

    def clean_slide_ids(self):
        return [RECORD_ID.clean(key) for key in self.cleaned_data["slide_ids"]]

    def clean_fluorescent(self):
        if len(self.data.getlist("fluorescent")) > 1:
            raise ValidationError("Select Yes or No.")
        return self.cleaned_data["fluorescent"]

    def reviewed_selection(self):
        token = self.evidence()
        try:
            stainer, keys = selection(self.cleaned_data["stainer"], self.cleaned_data["slide_ids"])
        except KeyError:
            raise ValidationError(INVALID) from None
        return {"stainer": stainer, "slide_ids": keys, "token": token}

    def submission(self):
        previous = self.reviewed_selection()
        if self.has_error("fluorescent"):
            raise ValidationError({"fluorescent": "Select Yes or No."})
        return {**previous, "fluorescent": self.cleaned_data.get("fluorescent")}


class RunScanForm(CheckForm):
    expected_id = forms.IntegerField(min_value=1, max_value=2**63 - 1, widget=forms.HiddenInput)

    def submission(self):
        data = super().submission()
        if len(self.data.getlist("expected_id")) != 1 or "expected_id" not in self.cleaned_data:
            raise ValidationError(INVALID)
        return {**data, "expected_id": self.cleaned_data["expected_id"]}


def reaction_field(label):
    return forms.ChoiceField(label=label, choices=[("", "Select a status"), *Reaction.choices])


class EndForm(EvidenceForm):
    control_reference = forms.CharField(
        label="Control slide reference",
        max_length=REFERENCE_MAX,
        required=False,
        help_text=(
            "Use the laboratory's reference. Leave blank only when all applicable statuses are "
            "Missing. Exclude patient details."
        ),
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )
    reaction = reaction_field("Reaction")
    positive = reaction_field("Positive reaction")
    negative = reaction_field("Negative reaction")

    def __init__(self, page, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not page.stain.needs_control:
            for name in ("control_reference", "reaction", "positive", "negative"):
                del self.fields[name]
        elif page.paired:
            del self.fields["reaction"]
        else:
            del self.fields["positive"]
            del self.fields["negative"]

    def hide_entry_fields(self):
        for name, field in self.fields.items():
            if name != "token":
                field.widget = forms.HiddenInput()

    def clean(self):
        cleaned = super().clean()
        for name in ("control_reference", "reaction", "positive", "negative"):
            values = self.data.getlist(name)
            if name not in self.fields and values:
                self.add_error(None, "Review the control fields for this run.")
                break
            if len(values) > 1:
                self.add_error(name, "Enter one value.")
        return cleaned


class EndReviewProof(forms.Form):
    review = forms.CharField(max_length=64, widget=forms.HiddenInput)


class AbandonForm(EvidenceForm):
    reason = NarrativeField(
        max_length=REASON_MAX,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text="Explain why this run needs to be abandoned. Exclude patient details.",
    )

    def clean_reason(self):
        if len(self.data.getlist("reason")) != 1:
            raise ValidationError("Enter one reason.")
        return self.cleaned_data["reason"]


def _plain():
    return forms.TextInput(attrs={"autocomplete": "off"})


class LotReasonForm(StyledForm, forms.Form):
    """Remove a lot, or the reason that a correction or a late entry carries."""

    reason = NarrativeField(
        label="Reason",
        max_length=REASON_MAX,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text="Kept with the run. Exclude patient details.",
    )


class LotForm(LotReasonForm):
    name = forms.CharField(
        label="Material",
        max_length=NAME_MAX,
        widget=_plain(),
        help_text="The reagent or antibody as its label names it. Exclude patient details.",
    )
    manufacturer = forms.CharField(
        label="Manufacturer",
        max_length=NAME_MAX,
        widget=_plain(),
        help_text="For a reagent the laboratory prepared, enter the laboratory's name.",
    )
    lot_number = forms.CharField(
        label="Lot number",
        max_length=LOT_NUMBER_MAX,
        widget=_plain(),
        help_text="Copy it exactly. Capitals and small letters count as the same.",
    )
    expires_on = forms.DateField(
        label="Expiry date",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="If the label gives no day, enter the day your laboratory's procedure uses.",
    )
    field_order = ("name", "manufacturer", "lot_number", "expires_on", "reason")

    def __init__(self, *args, needs_reason, **kwargs):
        super().__init__(*args, **kwargs)
        if not needs_reason:
            del self.fields["reason"]
