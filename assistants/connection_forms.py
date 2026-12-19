"""The approval a person gives an assistant, and an administrator ending someone's connection."""

from django import forms

from accounts.confirmation import ConfirmIdentity
from core.forms import StyledForm
from core.lab_profile_forms import GroupedForm

# Said under patient identity only where approving both brings signed text (registry.Offer).
SIGNED_TEXT = (
    " With clinical text too, the assistant can read as you the diagnoses and text of one signed "
    "report version at a time, each recorded as a reveal of the version."
)


class ConsentForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    """Approving asks again who is approving (accounts.confirmation); declining does not. Case
    work is a separate choice, offered only where the assistant allows it (registry.offer), and
    clinical text and patient identity further ones on top of case work. Patient identity is
    offered only to a person who may see patient information; approving it confirms it is them,
    which stands for the confirmation the laboratory may ask before a first reveal in a session."""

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
    patient_identity = forms.BooleanField(
        label="Also allow patient identity for this connection",
        required=False,
        help_text="This names the patient, and needs case work. The assistant can reveal as you "
        "one identifying detail of one case's patient at a time: the name, other names, date of "
        "birth with the age today, address, phone or active identifiers, a case's clinical age at "
        "collection or a part's container label. It can also find one patient by patient number "
        "or an identifier's exact value, never by name. Each detail it reveals and each patient "
        "it finds is recorded as yours through this assistant. Approving confirms it is you for "
        "these reveals. Leave this clear to connect without patient identity.",
    )
    groups = ()

    def __init__(self, *args, offer, **kwargs):
        super().__init__(*args, **kwargs)
        if not offer.case_tools:
            del self.fields["case_work"]
        if not (offer.case_tools and offer.text_tools):
            del self.fields["clinical_text"]
        if not (offer.case_tools and offer.patient_tools):
            del self.fields["patient_identity"]
        elif offer.signed_tools and "clinical_text" in self.fields:
            self.fields["patient_identity"].help_text += SIGNED_TEXT
        if choices := [
            name
            for name in ("case_work", "clinical_text", "patient_identity")
            if name in self.fields
        ]:
            self.groups = (("Patient information", choices),)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("clinical_text") and not cleaned.get("case_work"):
            self.add_error("clinical_text", "Also allow case work to allow clinical text.")
        if cleaned.get("patient_identity") and not cleaned.get("case_work"):
            self.add_error("patient_identity", "Also allow case work to allow patient identity.")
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
