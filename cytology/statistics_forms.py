"""A single laboratory year for the annual page and its download."""

import re

from django import forms

from core.forms import StyledForm


class StatisticsYearForm(StyledForm, forms.Form):
    year = forms.CharField(
        label="Year",
        required=False,
        strip=False,
        widget=forms.TextInput(
            attrs={"inputmode": "numeric", "autocomplete": "off", "spellcheck": "false"}
        ),
    )

    def __init__(self, data, *, current_year):
        super().__init__(data or None, initial={"year": f"{current_year:04d}"})
        self.current_year = current_year

    def clean_year(self):
        years = self.data.getlist("year")
        if not years:
            return self.current_year
        if len(years) != 1:
            raise forms.ValidationError("Enter just one year.")
        if not re.fullmatch(r"[0-9]{4}", years[0]):
            raise forms.ValidationError("Enter a year with four digits, such as 2020.")
        year = int(years[0])
        if not 1 <= year <= self.current_year:
            raise forms.ValidationError("Enter the current laboratory year or an earlier year.")
        return year

    def clean(self):
        if self.data.keys() - self.fields.keys():
            raise forms.ValidationError("This page accepts only a year. Submit the year below.")
        return super().clean()

    def selected_year(self):
        if not self.is_bound:
            return self.current_year
        return self.cleaned_data["year"] if self.is_valid() else None
