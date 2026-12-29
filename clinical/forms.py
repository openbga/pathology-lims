"""The forms that order clinical tests on a specimen, cancel an order, and record, review, return
and confirm a result, and the filters of the lists of tests to perform and results to review."""

import re

from django import forms
from django.core.exceptions import ValidationError

from catalog.clinical_models import (
    DECIMALS_MAX,
    LIMIT_DIGITS,
    ClinicalSection,
    ClinicalTest,
    ResultKind,
)
from core.forms import REASON_HELP, SearchFilter, StyledForm

from .models import REASON_MAX, TEXT_MAX, Comparator
from .results import CHOICE_MISSING, NUMBER_MISSING, Limit, field_name, places

NO_NAMES = "Leave out the patient's name and identifiers."
SIGN_WRONG = "Type < or >, then the number, such as <5. No other sign is taken."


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
    # The result the page showed: the order is not cancelled over one nobody saw.
    result = forms.IntegerField(min_value=0, widget=forms.HiddenInput)


class PlainNumberField(forms.DecimalField):
    """A number as a person writes one. Decimal alone also reads 7_2 as 72 and 1e2 as 100."""

    PLAIN = re.compile(r"[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)")

    def to_python(self, value):
        if isinstance(value, str) and value.strip() and not self.PLAIN.fullmatch(value.strip()):
            raise ValidationError(self.error_messages["invalid"], code="invalid")
        return super().to_python(value)


class ResultNumberField(PlainNumberField):
    """A number, or a Limit when it is typed after < or >."""

    def clean(self, value):
        typed = value.strip() if isinstance(value, str) else ""
        if not typed or typed[0] not in "<>≤≥=":
            return super().clean(value)
        if typed[0] not in Comparator.values or not self.PLAIN.fullmatch(typed[1:].strip()):
            raise ValidationError(SIGN_WRONG, code="invalid")
        return Limit(typed[0], super().clean(typed[1:]))


def _line_field(line):
    """The form field of one result field of the test as ordered. clinical.results decides."""
    if line["kind"] == ResultKind.NUMERIC:
        wrong = places(line["decimals"])
        return ResultNumberField(
            label=line["name"],
            max_digits=LIMIT_DIGITS - DECIMALS_MAX + line["decimals"],
            decimal_places=line["decimals"],
            error_messages={
                "required": NUMBER_MISSING,
                "invalid": wrong,
                "max_decimal_places": wrong,
            },
            help_text=f"{wrong.replace('Enter a', 'A')} Type < or > before a limit the result is "
            "below or above.",
            widget=forms.NumberInput(
                attrs={"unit": line["unit"]["symbol"]} if line["unit"] else {}
            ),
        )
    if line["kind"] == ResultKind.CHOICE:
        return forms.ChoiceField(
            label=line["name"],
            choices=[("", "Choose a result"), *((choice, choice) for choice in line["choices"])],
            error_messages={"required": CHOICE_MISSING, "invalid_choice": CHOICE_MISSING},
        )
    return forms.CharField(
        label=line["name"],
        required=False,
        max_length=TEXT_MAX,
        help_text="Optional. Leave out the patient's name and identifiers.",
        widget=forms.Textarea(attrs={"rows": 2, "autocomplete": "off"}),
    )


class _Lines(forms.Form):
    # The result the page was drawn from, 0 for none, and how often it had been returned or
    # confirmed: none when the page did not say.
    expected = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    steps = forms.IntegerField(min_value=0, required=False, widget=forms.HiddenInput)

    def __init__(self, *args, lines, correcting, **kwargs):
        super().__init__(*args, **kwargs)
        self.names = {line["id"]: field_name(line) for line in lines}
        for line in lines:
            self.fields[self.names[line["id"]]] = _line_field(line)
        self.fields["not_given"] = forms.TypedMultipleChoiceField(
            label="Results that cannot be given",
            required=False,
            coerce=int,
            choices=[(line["id"], line["name"]) for line in lines],
            error_messages={"invalid_choice": "Choose from the list."},
            help_text="Optional. Choose each one that has no result and leave it empty above, "
            "also when it is marked required.",
        )
        self.fields["not_given_reason"] = forms.CharField(
            label="Why they cannot be given",
            required=False,
            max_length=REASON_MAX,
            help_text="Needed when you choose a result above. Leave out the patient's name and "
            "identifiers.",
            widget=forms.Textarea(attrs={"rows": 2, "autocomplete": "off"}),
        )
        # A result that cannot be given is left empty: clinical.results refuses a value for it.
        chosen = {str(pk) for pk in self["not_given"].value() or ()}
        for line in lines:
            if str(line["id"]) in chosen:
                self.fields[self.names[line["id"]]].required = False
        if correcting:
            self.fields["reason"] = forms.CharField(
                label="Reason for correction",
                max_length=REASON_MAX,
                help_text=REASON_HELP,
                widget=forms.Textarea(attrs={"rows": 2}),
            )


class ResultForm(StyledForm, _Lines):
    """A field for each result field of the test, and a reason when a result is corrected."""

    def values(self):
        return {pk: self.cleaned_data[name] for pk, name in self.names.items()}


class ReviewForm(StyledForm, forms.Form):
    # The result the page showed, and how often it had been returned or confirmed: what came later
    # is not reviewed with it.
    result = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    steps = forms.IntegerField(min_value=0, required=False, widget=forms.HiddenInput)


class ReturnForm(ReviewForm):
    reason = forms.CharField(
        label="Reason for returning",
        max_length=REASON_MAX,
        help_text=f"Say what to check. {NO_NAMES} {REASON_HELP}",
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class ConfirmForm(ReviewForm):
    reason = forms.CharField(
        label="Reason for confirming",
        max_length=REASON_MAX,
        help_text=f"Say how it was checked. {NO_NAMES} {REASON_HELP}",
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class WorkFilter(SearchFilter):
    section = forms.ModelChoiceField(
        queryset=ClinicalSection.objects.all(), required=False, empty_label="All sections"
    )
    hold = forms.ChoiceField(
        required=False,
        choices=[("", "Any"), ("no", "Not on hold"), ("yes", "On hold")],
        label="Requisition hold",
    )


class PerformFilter(WorkFilter):
    returned = forms.ChoiceField(
        required=False,
        choices=[("", "Any"), ("no", "No result yet"), ("yes", "Returned")],
        label="Result",
    )
