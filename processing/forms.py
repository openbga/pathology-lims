from django import forms
from django.core.exceptions import ValidationError

from core.forms import SearchFilter, StyledForm
from core.lookups import RemoteSelectMultiple
from stations.forms import CheckForm, EvidenceForm

from .evidence import INVALID
from .models import NAME_MAX
from .pages import block_label
from .selectors import available


class RunFilter(SearchFilter):
    state = forms.ChoiceField(
        label="Status",
        required=False,
        choices=[("", "All statuses"), ("open", "Open"), ("ended", "Ended")],
    )


class RunNames(StyledForm, forms.Form):
    processor = forms.CharField(
        max_length=NAME_MAX, help_text="Use the laboratory's processor name."
    )
    program = forms.CharField(max_length=NAME_MAX, help_text="Use the laboratory's program name.")

    def clean(self):
        cleaned = super().clean()
        if self.is_bound:
            for name in ("processor", "program"):
                if len(self.data.getlist(name)) != 1:
                    self.add_error(name, "Enter one name.")
        return cleaned


class CassetteChoice(forms.ModelMultipleChoiceField):
    def label_from_instance(self, block):
        return block_label(block)

    def clean(self, value):
        if isinstance(value, list) and len(value) != len(set(value)):
            raise ValidationError("Select each cassette only once.")
        return super().clean(value)


class StartReviewForm(RunNames):
    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["block_ids"] = CassetteChoice(
            queryset=available(user),
            label="Expected cassettes",
            help_text="Search by full cassette identifier. Select every cassette you plan to run.",
            widget=RemoteSelectMultiple("processing-cassettes", attrs={"class": "form-select"}),
            error_messages={"invalid_choice": "Choose active cassettes on open cases."},
        )

    def selection(self):
        if self.is_valid():
            return {
                "processor": self.cleaned_data["processor"],
                "program": self.cleaned_data["program"],
                "block_ids": [block.pk for block in self.cleaned_data["block_ids"]],
            }
        return None


def _record_id(value):
    return forms.IntegerField(min_value=1, max_value=2**63 - 1).clean(value)


class StartConfirmationForm(RunNames, EvidenceForm):
    # Keep the reviewed names and IDs. Eligibility and replay are checked by the service.
    processor = forms.CharField(max_length=NAME_MAX, widget=forms.HiddenInput)
    program = forms.CharField(max_length=NAME_MAX, widget=forms.HiddenInput)
    block_ids = forms.Field(widget=forms.MultipleHiddenInput)

    def clean_block_ids(self):
        return [_record_id(value) for value in self.cleaned_data["block_ids"]]

    def submission(self):
        self.evidence()
        if not self.is_valid():
            raise ValidationError(INVALID)
        return self.cleaned_data


class RunScanForm(CheckForm):
    expected_id = forms.IntegerField(min_value=1, max_value=2**63 - 1, widget=forms.HiddenInput)

    def submission(self):
        data = super().submission()
        if len(self.data.getlist("expected_id")) != 1 or "expected_id" not in self.cleaned_data:
            raise ValidationError(INVALID)
        return {**data, "expected_id": self.cleaned_data["expected_id"]}
