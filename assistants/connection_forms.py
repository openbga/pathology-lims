"""The approval a person gives an assistant, and an administrator ending someone's connection."""

from django import forms

from accounts.confirmation import ConfirmIdentity
from core.forms import StyledForm
from core.lab_profile_forms import GroupedForm


class ConsentForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    """Approving asks again who is approving (accounts.confirmation); declining does not. Case
    work is a separate choice, offered only where the assistant allows it (registry.offer)."""

    approval = forms.CharField(widget=forms.HiddenInput)
    case_work = forms.BooleanField(
        label="Also allow case work for this connection",
        required=False,
        help_text="This is patient information. Through the look-ups listed above, the "
        "assistant can read as you case numbers with their dates, the patient number, sex and "
        "age range, parts, blocks, slides, the assigned pathologist and report versions. Each "
        "case it opens is recorded as a read by you through this assistant. Leave this clear to "
        "connect without case work.",
    )
    groups = ()

    def __init__(self, *args, offer, **kwargs):
        super().__init__(*args, **kwargs)
        if offer.case_tools:
            self.groups = (("Patient information", ["case_work"]),)
        else:
            del self.fields["case_work"]


class EndConnectionForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Kept with the connection and shown on All assistant connections. Leave out "
        "patient information.",
    )
    groups = (("End access", ["reason"]),)
