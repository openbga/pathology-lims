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
