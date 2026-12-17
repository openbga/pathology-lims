"""A scan is never redisplayed. Only the signed evidence and the next empty field go back."""

from django import forms
from django.core.exceptions import ValidationError

from core.forms import StyledForm

from .identifiers import parse
from .submissions import INVALID


class EvidenceForm(StyledForm, forms.Form):
    token = forms.CharField(strip=False, max_length=512, widget=forms.HiddenInput)

    def evidence(self):
        self.is_valid()
        if len(self.data.getlist("token")) != 1 or "token" not in self.cleaned_data:
            raise ValidationError(INVALID)
        return self.cleaned_data["token"]


class ScanForm(EvidenceForm):
    # A maxlength could turn a longer, invalid scan into a shorter valid one in the browser.
    identifier = forms.CharField(
        strip=False,
        help_text="Scan or type the full identifier in uppercase, including hyphens. Press Enter.",
        widget=forms.TextInput(
            attrs={
                "autocomplete": "off",
                "autofocus": True,
                "autocorrect": "off",
                "spellcheck": "false",
            }
        ),
    )

    def submission(self):
        """Even an empty or unreadable label is an attempt. Never choose among duplicates."""
        token = self.evidence()
        identifier = self.cleaned_data.get("identifier", "")
        if len(self.data.getlist("identifier")) != 1 or parse(identifier) is None:
            identifier = ""
        return {"token": token, "identifier": identifier}


class CheckForm(ScanForm):
    location_id = forms.RegexField(
        regex=r"\A[1-9][0-9]{0,18}\Z",
        required=False,
        strip=False,
        label="Verify at location",
        help_text="Optional for this scan. Leave blank to keep the current location.",
        widget=forms.Select,
    )

    def show_locations(self, locations):
        field = self.fields["location_id"]
        field.widget.choices = [("", "No location selected"), *((p.pk, str(p)) for p in locations)]
        if not locations:
            field.help_text = (
                "No active internal locations are available. You can still verify the identifier."
            )

    def submission(self):
        submission = super().submission()
        if len(self.data.getlist("location_id")) > 1 or "location_id" not in self.cleaned_data:
            raise ValidationError(INVALID)
        location_id = self.cleaned_data["location_id"]
        place = int(location_id) if location_id else None
        if place is not None and place >= 2**63:
            raise ValidationError(INVALID)
        return {**submission, "location_id": place}
