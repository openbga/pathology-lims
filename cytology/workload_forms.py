"""Exact, attributable workload declarations and settings."""

from django import forms
from django.core.validators import MaxValueValidator

from cases.forms import DATE
from core.forms import StyledForm

from .workload_models import MONTHS_MAX, NOTE_MAX, REASON_MAX, SLIDE_MAX

PRIVATE_HELP = "Leave out patient information."


def whole_number(label, maximum, unit):
    return forms.IntegerField(
        label=label,
        min_value=1,
        max_value=maximum,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "unit": unit}),
    )


class WorkloadDateForm(StyledForm, forms.Form):
    day = forms.DateField(label="Laboratory date", input_formats=["%Y-%m-%d"], widget=DATE)


class WorkloadEditForm(StyledForm, forms.Form):
    reason = forms.CharField(
        required=False,
        max_length=REASON_MAX,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=f"Kept with this change in the history. {PRIVATE_HELP}",
    )
    expected_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    field_order = ("hours", "note", "maximum", "review_months", "limit", "assessed_on", "reason")
    never_kept_fields = ("note", "reason")

    def __init__(self, data, *, head, fields):
        initial = {"expected_revision": head.sequence if head else 0}
        if head:
            initial.update({name: getattr(head, name) for name in fields})
        super().__init__(data, initial=initial)
        self.fields["reason"].required = head is not None

    def clean(self):
        cleaned = super().clean()
        for name in self.fields:
            if len(self.data.getlist(name)) != 1:
                raise forms.ValidationError("The submission was incomplete. Open the form again.")
        return cleaned


class WorkloadDayForm(WorkloadEditForm):
    hours = forms.DecimalField(
        label="Screening hours",
        required=False,
        min_value=0,
        decimal_places=2,
        widget=forms.TextInput(attrs={"inputmode": "decimal", "unit": "hours"}),
    )
    note = forms.CharField(
        required=False,
        max_length=NOTE_MAX,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=PRIVATE_HELP,
    )

    def __init__(self, data, *, head, day_hours):
        super().__init__(data, head=head, fields=("hours", "note"))
        self.fields["hours"].validators.append(MaxValueValidator(day_hours))
        self.fields["hours"].help_text = (
            "Use up to two decimal places. Zero means you are declaring zero hours. "
            "Blank leaves the hours unentered."
        )


class WorkloadLimitForm(WorkloadEditForm):
    limit = whole_number("Personal limit", SLIDE_MAX, "slides")
    assessed_on = forms.DateField(label="Assessment date", input_formats=["%Y-%m-%d"], widget=DATE)

    def __init__(self, data, *, head):
        super().__init__(data, head=head, fields=("limit", "assessed_on"))


class WorkloadPolicyForm(WorkloadEditForm):
    maximum = whole_number("Laboratory maximum", SLIDE_MAX, "slides")
    review_months = whole_number("Reassessment period", MONTHS_MAX, "months")

    def __init__(self, data, *, head):
        super().__init__(data, head=head, fields=("maximum", "review_months"))
