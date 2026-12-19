"""Administrator forms for assistant access. Each asks again who is making the change
(accounts.confirmation) and takes a reason; the confirmation fields never reach the service."""

from django import forms

from accounts.confirmation import ConfirmIdentity
from accounts.roles import ROLE_LABELS
from core.forms import StyledForm


class Lines(forms.CharField):
    """One host or return address per line. Keep the original input on validation errors."""

    def __init__(self, **kwargs):
        super().__init__(widget=forms.Textarea(attrs={"rows": 3, "spellcheck": "false"}), **kwargs)

    def prepare_value(self, value):
        return "\n".join(value) if isinstance(value, list) else value

    def clean(self, value):
        lines = super().clean(value).splitlines()
        return [line.strip() for line in lines if line.strip()]


class Sections:
    # The form's sections for includes/form_sections.html.
    def grouped(self):
        return [(legend, [self[name] for name in names]) for legend, names in self.sections]


class ChangeForm(ConfirmIdentity, StyledForm, Sections, forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="Kept with the change in History. Leave out patient information and credentials.",
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)


class PolicyForm(ChangeForm):
    is_enabled = forms.BooleanField(
        label="Switch on assistant access",
        required=False,
        help_text="Switching it off ends every connection. Switching it on again needs new "
        "approvals.",
    )
    roles = forms.MultipleChoiceField(
        label="Staff roles that may connect",
        choices=ROLE_LABELS.items(),
        required=False,
        help_text="A person must hold a selected role directly. Administrators also need a "
        "selected role. Removing a role ends the connections of people who no longer hold one.",
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )
    metadata_hosts = Lines(
        label="Metadata hosts",
        required=False,
        help_text="One exact public host per line, such as assistant.example. List only hosts you "
        "trust to name assistants and their return addresses. Removing a host ends its "
        "connections.",
    )
    lifetime_days = forms.IntegerField(
        label="Longest life of a connection",
        min_value=1,
        max_value=90,
        help_text="Days from approval, 1 to 90.",
    )
    idle_days = forms.IntegerField(
        label="End after days without use",
        min_value=1,
        max_value=30,
        help_text="Days from the last use or the approval, 1 to 30.",
    )
    calls_per_minute = forms.IntegerField(
        label="Calls per minute",
        min_value=1,
        max_value=2147483647,
        help_text="A separate limit for each connection.",
    )
    sections = (
        ("Who can connect", ["is_enabled", "roles", "metadata_hosts"]),
        ("Connection limits", ["lifetime_days", "idle_days", "calls_per_minute"]),
        ("Reason for the change", ["reason"]),
    )


class ClientForm(ChangeForm):
    name = forms.CharField(
        label="Assistant name",
        max_length=120,
        help_text="Shown when a person approves a connection. Renaming ends its connections.",
    )
    client_id = forms.CharField(
        label="Client ID",
        max_length=512,
        help_text="The exact public identifier the assistant sends. It cannot change later. "
        "Never enter a secret.",
    )
    redirect_uris = Lines(
        label="Return addresses",
        help_text="One exact HTTPS address per line. A program on the person's own computer can "
        "use http://127.0.0.1 or http://[::1] with a fixed port. Removing an address ends its "
        "connections.",
    )
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        help_text="This registration takes the place of any metadata document for its client ID. "
        "Clearing Active blocks it, switches its case work, clinical text and patient identity off "
        "and ends its connections.",
    )
    agreement = forms.CharField(
        label="Agreement statement",
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="State that the laboratory has a written agreement covering patient information "
        "sent to the service behind this assistant, and name it. The statement is kept with your "
        "name and the date. The application judges nothing: whether an agreement is needed, and "
        "whether this one covers the use, is the laboratory's decision. Changing or clearing it "
        "ends the connections approved for case work.",
    )
    case_work = forms.BooleanField(
        label="Allow case work",
        required=False,
        help_text="Case work is patient information: case numbers with their dates, the patient "
        "number, sex and age range, parts, blocks, slides, the assigned pathologist and report "
        "versions. It needs Active and an agreement statement. Each person must also approve it "
        "for their own connection. Clearing it switches clinical text and patient identity off "
        "too and ends the connections approved for case work.",
    )
    clinical_text = forms.BooleanField(
        label="Allow clinical text",
        required=False,
        help_text="Clinical text is patient information too: the clinical history and clinical "
        "diagnosis from the requisition and each part's site and gross description, one case at a "
        "time and never in a list. It needs case work. Each person must also approve it for their "
        "own connection. Clearing it ends the connections approved for clinical text.",
    )
    patient_identity = forms.BooleanField(
        label="Allow patient identity",
        required=False,
        help_text="Patient identity is a patient's identifying details: name, other names, date "
        "of birth with the age today, address, phone and active identifiers, a case's clinical "
        "age at collection and a part's container label, one detail at a time, and finding one "
        "patient by number or an identifier's exact value. It needs case work, and reaches only "
        "people who hold Can view patient information and approve it for their own connection. "
        "Each detail sent is recorded as a reveal, each patient found as a read or as found by "
        "an identifier. Clearing it ends the connections approved for patient identity.",
    )
    sections = (
        ("Registration", ["name", "client_id", "redirect_uris", "is_active"]),
        ("Patient information", ["agreement", "case_work", "clinical_text", "patient_identity"]),
        ("Reason for the change", ["reason"]),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["client_id"].disabled = bool(self.initial.get("client_id"))
