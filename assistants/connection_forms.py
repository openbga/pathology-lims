"""The approval a person gives an assistant, and an administrator ending someone's connection."""

from django import forms

from accounts.confirmation import ConfirmIdentity
from core.forms import StyledForm
from core.lab_profile_forms import GroupedForm


class ConsentForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    """Approving asks again who is approving (accounts.confirmation); declining does not. Case
    work is a separate choice, offered only where the assistant allows it (registry.offer), and
    clinical text a further one on top of case work."""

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
    clinical_text = forms.BooleanField(
        label="Also allow clinical text for this connection",
        required=False,
        help_text="This is patient information too, and needs case work. The assistant can read "
        "as you the clinical history and clinical diagnosis from the requisition and each part's "
        "site and gross description, for one case at a time. The text is as staff typed it and can "
        "contain a name. Each case it reads is recorded as a read by you through this assistant. "
        "Leave this clear to connect without clinical text.",
    )
    groups = ()

    def __init__(self, *args, offer, **kwargs):
        super().__init__(*args, **kwargs)
        if not offer.case_tools:
            del self.fields["case_work"]
        if not (offer.case_tools and offer.text_tools):
            del self.fields["clinical_text"]
        if choices := [name for name in ("case_work", "clinical_text") if name in self.fields]:
            self.groups = (("Patient information", choices),)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("clinical_text") and not cleaned.get("case_work"):
            self.add_error("clinical_text", "Also allow case work to allow clinical text.")
        return cleaned


class EndConnectionForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Kept with the connection and shown on All assistant connections. Leave out "
        "patient information.",
    )
    groups = (("End access", ["reason"]),)
