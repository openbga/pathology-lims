"""The approval a person gives an assistant, and an administrator ending someone's connection."""

from django import forms

from accounts.confirmation import ConfirmIdentity
from core.forms import StyledForm
from core.lab_profile_forms import GroupedForm


class ConsentForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    """Approving asks again who is approving (accounts.confirmation); declining does not."""

    approval = forms.CharField(widget=forms.HiddenInput)
    groups = ()


class EndConnectionForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Kept with the connection and shown on All assistant connections. Leave out "
        "patient information.",
    )
    groups = (("End access", ["reason"]),)
