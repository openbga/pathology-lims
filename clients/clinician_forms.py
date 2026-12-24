"""Forms of the clinician pages and the identifier scheme pages (clients.clinician_views)."""

from django import forms

from core.forms import ActiveFilter, GroupedForm, StyledForm
from core.lookups import RemoteSelect
from core.widgets import TelInput

from .clinician_selectors import offered_schemes
from .clinicians import normalise_code
from .models import (
    CLINICIAN_HISTORY_HELP,
    KEY_MAX,
    Client,
    ClientSite,
    Clinician,
    IdentifierScheme,
    UrgentContact,
)

IDENTIFIER_HELP = (
    "Exactly as written, apart from spaces before or after it. Compared by its letters and digits "
    "only, so spaces, hyphens and capitals do not matter."
)
DUPLICATE_LABEL = "This is a different clinician: save anyway"
DUPLICATE_HELP = "Another active clinician holds this identifier under the same scheme."
PERSONAL_HELP = (
    "The history records that a name or contact detail was given or changed, never its value."
)


class CodeField(forms.CharField):
    """A code as it is stored: spaces removed and letters as capitals before the model's checks."""

    def to_python(self, value):
        return normalise_code(super().to_python(value))


def offer_confirmation(form, duplicates):
    """Keep the form's "save anyway" box only once the service has found another active clinician
    holding the identifier (`duplicates`), with a hidden field carrying the signed token of what
    the notice showed, so the next post shows the box again and the service can compare what the
    person confirmed with what holds then."""
    if duplicates:
        form.fields["confirm_duplicates_offered"] = forms.CharField(
            widget=forms.HiddenInput, required=False
        )
    else:
        del form.fields["confirm_duplicates"]


class SiteChoiceField(forms.ModelChoiceField):
    """One of an organization's sites, named as on its page: its name and code. The organization
    is fixed above the field, so it is not repeated."""

    def label_from_instance(self, site):
        return f"{site.name} ({site.code})" if site.code else site.name


class SchemeChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, scheme):
        return scheme.name if scheme.is_active else f"{scheme.name}, retired"


# --- Identifier schemes ------------------------------------------------------------------------


class SchemeForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        (
            "Scheme",
            (
                ("name", "col-md-8"),
                ("code", "col-md-4"),
                ("kind", "col-md-6"),
                ("description", "col-12"),
            ),
        ),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = IdentifierScheme
        fields = ["name", "code", "kind", "description"]
        field_classes = {"code": CodeField}
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}
        labels = {"name": "Scheme name", "kind": "Used for"}
        help_texts = {
            "name": "As staff call it, such as National provider number, Professional "
            "registration number or Medical record number.",
            "kind": "It never changes once saved. A number that names the patient, such as a "
            "medical record or patient account number, is for patients: only staff with the "
            "permission see it. A case scheme is for a number another system gave the case, such "
            "as an order number.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "kind" in self.fields:
            # A post without it (a form drawn before schemes had a kind) records a clinician scheme.
            self.fields["kind"].required = False

    def clean_kind(self):
        return self.cleaned_data.get("kind") or IdentifierScheme.Kind.CLINICIAN


class SchemeEditForm(SchemeForm):
    """Edit: the code never changes, so it is shown on the page and not a field."""

    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for change",
        help_text=CLINICIAN_HISTORY_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    class Meta(SchemeForm.Meta):
        fields = ["name", "description", "is_active"]
        help_texts = {
            **SchemeForm.Meta.help_texts,
            "is_active": "Clear to retire the scheme. Identifiers recorded under it keep it, and "
            "it is no longer offered for new ones.",
        }


# --- Clinicians --------------------------------------------------------------------------------


class ClinicianForm(GroupedForm, StyledForm, forms.ModelForm):
    """New clinician: their details, the organization they work at (preset from its page, or chosen
    here) with, when preset, one of its sites, and a first identifier. More organizations and
    identifiers are added on the clinician's page."""

    client = forms.ModelChoiceField(
        queryset=Client.objects.filter(is_active=True),
        widget=RemoteSelect("active-clients"),
        label="Client organization",
        help_text="An organization the clinician orders work for. Add others, and sites, on the "
        "clinician's page.",
    )
    site = SiteChoiceField(
        queryset=ClientSite.objects.none(),
        required=False,
        empty_label="The organization as a whole",
        label="Site",
        help_text="The site the clinician works at, if only one of the organization's.",
    )
    identifier_scheme = SchemeChoiceField(
        queryset=IdentifierScheme.objects.none(),
        required=False,
        empty_label="No identifier yet",
        label="Identifier scheme",
    )
    identifier_value = forms.CharField(
        required=False, max_length=60, label="Identifier", help_text=IDENTIFIER_HELP
    )
    confirm_duplicates = forms.BooleanField(
        required=False, label=DUPLICATE_LABEL, help_text=DUPLICATE_HELP
    )

    groups = (
        (
            "Clinician",
            (
                ("family_name", "col-md-5"),
                ("given_names", "col-md-4"),
                ("credentials", "col-md-3"),
            ),
        ),
        ("Works at", (("client", "col-md-7"), ("site", "col-md-5"))),
        (
            "Reaching the clinician",
            (
                ("phone", "col-md-4"),
                ("fax", "col-md-4"),
                ("email", "col-md-4"),
                ("urgent_contact", "col-md-4"),
                ("urgent_contact_note", "col-md-8"),
            ),
        ),
        ("Identifier", (("identifier_scheme", "col-md-5"), ("identifier_value", "col-md-7"))),
        ("Notes", (("notes", "col-12"),)),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
        ("Confirm", (("confirm_duplicates", "col-12"),)),
    )

    class Meta:
        model = Clinician
        fields = [
            "family_name",
            "given_names",
            "credentials",
            "phone",
            "fax",
            "email",
            "urgent_contact",
            "urgent_contact_note",
            "notes",
        ]
        labels = {"family_name": "Family name", "notes": "Internal notes"}
        widgets = {
            "phone": TelInput(),
            "fax": TelInput(attrs={"autocomplete": "off"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }
        help_texts = {"family_name": PERSONAL_HELP}

    def __init__(self, *args, client=None, duplicates=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["urgent_contact"].choices = [("", "Not recorded"), *UrgentContact.choices]
        if "identifier_scheme" in self.fields:
            self.fields["identifier_scheme"].queryset = offered_schemes()
        if "client" in self.fields:
            if client is not None:
                # Preset from the organization's page: fixed here, with its sites to choose from.
                del self.fields["client"]
                self.fields["site"].queryset = client.sites.filter(is_active=True).order_by(
                    "name", "pk"
                )
            else:
                del self.fields["site"]
        self.preset_client = client
        offer_confirmation(self, duplicates)
        self.order_fields([name for _legend, layout in self.groups for name, _css in layout])

    def clean(self):
        data = super().clean()
        scheme, value = data.get("identifier_scheme"), data.get("identifier_value")
        if scheme and not value:
            self.add_error("identifier_value", "Write the identifier, or clear its scheme.")
        if value and not scheme:
            self.add_error("identifier_scheme", "Choose the identifier's scheme.")
        return data

    def details(self):
        """The cleaned details as clients.clinicians takes them."""
        return {
            name: self.cleaned_data[name]
            for name in self.Meta.fields + (["is_active"] if "is_active" in self.fields else [])
            if name in self.cleaned_data
        }

    def place(self):
        """(organization id, site id or None) the clinician is recorded at."""
        client = self.preset_client or self.cleaned_data["client"]
        site = self.cleaned_data.get("site")
        return client.pk, site.pk if site else None

    def identifiers(self):
        scheme = self.cleaned_data.get("identifier_scheme")
        return [(scheme, self.cleaned_data["identifier_value"])] if scheme else []


class ClinicianEditForm(ClinicianForm):
    """Edit: organizations and identifiers are kept on the clinician's page, so neither is a field
    here."""

    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for change",
        help_text=CLINICIAN_HISTORY_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    class Meta(ClinicianForm.Meta):
        fields = [*ClinicianForm.Meta.fields, "is_active"]
        help_texts = {
            **ClinicianForm.Meta.help_texts,
            "is_active": "Clear to deactivate the clinician. Their record and history stay "
            "readable.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("client", "site", "identifier_scheme", "identifier_value"):
            self.fields.pop(name, None)
        if "confirm_duplicates" in self.fields:
            self.fields[
                "confirm_duplicates"
            ].help_text = "Another active clinician holds one of this clinician's identifiers."


# --- Identifiers and organizations -------------------------------------------------------------


class IdentifierForm(GroupedForm, StyledForm, forms.Form):
    """Add an identifier to a clinician."""

    scheme = SchemeChoiceField(
        queryset=IdentifierScheme.objects.none(), empty_label="Choose a scheme"
    )
    value = forms.CharField(max_length=60, label="Identifier", help_text=IDENTIFIER_HELP)
    confirm_duplicates = forms.BooleanField(
        required=False, label=DUPLICATE_LABEL, help_text=DUPLICATE_HELP
    )

    groups = (
        ("Identifier", (("scheme", "col-md-5"), ("value", "col-md-7"))),
        ("Confirm", (("confirm_duplicates", "col-12"),)),
    )

    def __init__(self, *args, duplicates=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["scheme"].queryset = offered_schemes()
        offer_confirmation(self, duplicates)


class StatusForm(GroupedForm, StyledForm, forms.Form):
    """Deactivate or reactivate one of a clinician's identifiers or organization links, with a
    reason."""

    is_active = forms.BooleanField(required=False, label="Active")
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for change",
        help_text=CLINICIAN_HISTORY_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    confirm_duplicates = forms.BooleanField(
        required=False, label=DUPLICATE_LABEL, help_text=DUPLICATE_HELP
    )

    groups = (
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
        ("Confirm", (("confirm_duplicates", "col-12"),)),
    )

    def __init__(self, *args, duplicates=False, status_help="", **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["is_active"].help_text = status_help
        offer_confirmation(self, duplicates)


class OrganizationChoiceForm(StyledForm, forms.Form):
    """The first step of linking a clinician to an organization: which organization (sent with
    GET, so the next step can offer its sites)."""

    client = forms.ModelChoiceField(
        queryset=Client.objects.filter(is_active=True),
        widget=RemoteSelect("active-clients"),
        label="Client organization",
    )


class AffiliationForm(GroupedForm, StyledForm, forms.Form):
    """Link a clinician to an organization chosen in the first step: to the organization as a
    whole, or to one of its active sites."""

    site = SiteChoiceField(
        queryset=ClientSite.objects.none(),
        required=False,
        empty_label="The organization as a whole",
        label="Site",
        help_text="Choose a site when the clinician works at only some of the organization's.",
    )

    groups = (("Site", (("site", "col-md-8"),)),)

    def __init__(self, *args, client, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["site"].queryset = client.sites.filter(is_active=True).order_by("name", "pk")


class ClinicianFilter(ActiveFilter):
    # As long as an identifier's longest matching spelling, so the full spelling of any
    # identifier that can be saved finds it.
    q = forms.CharField(required=False, max_length=KEY_MAX, label="Search")
    client = forms.ModelChoiceField(
        queryset=Client.objects.order_by("name", "pk"),
        required=False,
        widget=RemoteSelect("clients"),
        label="Client organization",
        empty_label="Any organization",
    )
    scheme = forms.ModelChoiceField(
        queryset=IdentifierScheme.objects.filter(kind=IdentifierScheme.Kind.CLINICIAN).order_by(
            "name", "pk"
        ),
        required=False,
        label="Identifier scheme",
        empty_label="Any or none",
    )
    urgent = forms.ChoiceField(
        required=False,
        choices=[("", "Recorded or not"), ("none", "Not recorded")],
        label="Urgent contact",
    )


class SchemeFilter(ActiveFilter):
    kind = forms.ChoiceField(
        required=False,
        choices=[("", "Any use"), *IdentifierScheme.Kind.choices],
        label="Used for",
    )
