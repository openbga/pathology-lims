"""The forms that order clinical tests on a specimen and cancel an order."""

from django import forms

from catalog.clinical_models import ClinicalTest
from core.forms import REASON_HELP, StyledForm

from .models import REASON_MAX


class TestChoices(forms.ModelMultipleChoiceField):
    __test__ = False  # no pytest class

    def label_from_instance(self, test):
        return f"{test.name} ({test.code}), {test.section.name}"


class OrderForm(StyledForm, forms.Form):
    tests = TestChoices(
        queryset=ClinicalTest.objects.none(),
        label="Tests",
        error_messages={
            "required": "Choose at least one test.",
            "invalid_choice": "A test you chose is no longer offered for this specimen. Choose "
            "from the list.",
        },
        help_text="Active tests with result fields that are performed on this specimen type and "
        "are not already ordered on this specimen.",
    )

    def __init__(self, *args, offered, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tests"].queryset = offered


class CancelForm(StyledForm, forms.Form):
    reason = forms.CharField(
        label="Reason for cancelling",
        max_length=REASON_MAX,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
