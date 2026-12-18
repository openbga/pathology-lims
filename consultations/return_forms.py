"""Input for recording and revising a return of received material."""

from django import forms

from core.forms import StyledForm
from core.ids import whole_number
from custody.material import valid_id

from .return_models import CARRIER_MAX, REASON_MAX


class EvidenceForm(StyledForm, forms.Form):
    token = forms.CharField(max_length=512, strip=False, widget=forms.HiddenInput)

    def clean(self):
        data = super().clean()
        for name, field in self.fields.items():
            if not isinstance(
                field.widget, (forms.CheckboxSelectMultiple, forms.MultipleHiddenInput)
            ):
                if len(self.data.getlist(name)) > 1:
                    self.add_error(name, "Give one value.")
        return data


class SelectForm(EvidenceForm):
    line_ids = forms.TypedMultipleChoiceField(
        label="Received items",
        coerce=int,
        widget=forms.CheckboxSelectMultiple,
        error_messages={"invalid_choice": "Choose only available received items on this case."},
    )
    location_revision_id = forms.TypedChoiceField(
        label="Outside location",
        coerce=int,
        error_messages={"invalid_choice": "Choose an active outside location."},
    )

    def __init__(self, *args, options, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["line_ids"].choices = [
            (item.pk, f"{item.identifier} · {item.location}") for item in options.actionable
        ]
        self.fields["location_revision_id"].choices = [("", "Choose an outside location")] + [
            (location.pk, str(location)) for location in options.locations
        ]


class DetailsForm(EvidenceForm):
    returned_on = forms.DateField(
        label="Return date",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="Use the date in the laboratory's time zone.",
    )
    carrier = forms.CharField(
        label="Carrier",
        max_length=CARRIER_MAX,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
        help_text="Leave out patient names, identifiers and other patient details.",
    )


class RecordForm(DetailsForm):
    selection_token = forms.CharField(max_length=512, strip=False, widget=forms.HiddenInput)
    line_ids = forms.Field(widget=forms.MultipleHiddenInput)
    location_revision_id = forms.IntegerField(
        min_value=1, max_value=2**63 - 1, widget=forms.HiddenInput
    )
    confirmed = forms.BooleanField(label="I confirm this location is for the referring laboratory.")

    def clean_line_ids(self):
        ids = [whole_number(value) for value in self.cleaned_data["line_ids"]]
        if not ids or not all(valid_id(pk) for pk in ids) or len(ids) != len(set(ids)):
            raise forms.ValidationError("Choose one or more different received items.")
        return ids

    def submission(self):
        return {
            name: value for name, value in self.cleaned_data.items() if name != "selection_token"
        }


class VoidForm(EvidenceForm):
    reason = forms.CharField(
        label="Reason",
        max_length=REASON_MAX,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text="Kept with the change in the return history. Leave out patient details.",
    )


class CorrectForm(DetailsForm, VoidForm):
    pass
