"""Forms for the rescreening policy and the actions on a selected case."""

from django import forms

from cases.models import NARRATIVE_HELP
from core.forms import StyledForm

from .gynecology_forms import HistoryTextField
from .gynecology_models import REASON_MAX


class ReasonForm(StyledForm, forms.Form):
    patient_information_fields = ("reason",)
    reason = HistoryTextField(
        label="Reason",
        max_length=REASON_MAX,
        help_text=NARRATIVE_HELP,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
    )


class RescreenPolicyForm(ReasonForm):
    percent = forms.IntegerField(
        label="Random selection percentage",
        min_value=10,
        max_value=100,
        help_text="Enter a whole number from 10 to 100.",
        widget=forms.TextInput(attrs={"inputmode": "numeric", "unit": "%"}),
    )
    expected_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    field_order = ("percent", "reason", "expected_revision")

    def __init__(self, data=None, *, head):
        super().__init__(
            data,
            initial={
                "percent": head.percent if head else None,
                "expected_revision": head.sequence if head else 0,
            },
        )


class RescreenActionForm(ReasonForm):
    evidence = forms.CharField(min_length=64, max_length=64, widget=forms.HiddenInput)

    def __init__(self, data=None, *, action, review, evidence, choices):
        super().__init__(data, initial={"evidence": evidence})
        if action == "draw" or (action == "rescreen" and not review.results):
            del self.fields["reason"]
        if action in {"rescreen", "correct", "decide"}:
            prior = None
            if action == "correct":
                prior = review.state.result_effective_id
            elif action == "decide" and review.decision:
                prior = review.decision.interpretation_id
            self.fields["interpretation"] = forms.TypedChoiceField(
                label="Interpretation",
                choices=[("", "Choose an interpretation"), *choices],
                initial=prior,
                coerce=int,
                widget=forms.Select(attrs={"class": "form-select", "autocomplete": "off"}),
                error_messages={"invalid_choice": "Choose an interpretation shown on this form."},
            )
        self.order_fields(["interpretation", "reason", "evidence"])
