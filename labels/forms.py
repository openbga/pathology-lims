"""Forms for the current label layout and one bench PDF."""

from decimal import Decimal

from django import forms

from core.forms import StyledForm

from .models import Barcode

PATIENT_FREE = "Leave out patient information. The reason stays in the history."


class LayoutForm(StyledForm, forms.Form):
    width_mm = forms.DecimalField(
        label="Width (mm)",
        min_value=Decimal("0.01"),
        max_digits=5,
        decimal_places=2,
        widget=forms.TextInput(attrs={"inputmode": "decimal"}),
    )
    height_mm = forms.DecimalField(
        label="Height (mm)",
        min_value=Decimal("0.01"),
        max_digits=5,
        decimal_places=2,
        widget=forms.TextInput(attrs={"inputmode": "decimal"}),
    )
    barcode = forms.ChoiceField(choices=Barcode.choices, label="Barcode")
    include_name = forms.BooleanField(label="Print the patient's name", required=False)
    reason = forms.CharField(
        label="Reason",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text=PATIENT_FREE,
    )
    expected_revision = forms.IntegerField(
        label="Layout revision", min_value=0, widget=forms.HiddenInput
    )


class PrintForm(StyledForm, forms.Form):
    reason = forms.CharField(
        label="Reprint reason",
        required=False,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 2, "autocomplete": "off"}),
        help_text=f"Required if any selected item has a PDF already. {PATIENT_FREE}",
    )
    expected_revision = forms.IntegerField(
        label="Layout revision", min_value=0, widget=forms.HiddenInput
    )
