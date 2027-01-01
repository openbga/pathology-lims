"""The order form of the client portal and the search of its lists.

Everything that identifies the patient is a `patient_information_fields` entry: never kept as
typing (accounts.kept), nor by the browser to offer again."""

import uuid

from django import forms

from cases.forms import DATE
from cases.models import NARRATIVE_HELP, Laterality
from catalog.selectors import offered_sex_values, unknown_sex_value
from clients.models import Client, ClientSite
from core.forms import GroupedForm, SearchFilter, StyledForm
from core.grids import PAGE_SIZES
from core.lookups import RemoteSelect
from patients.forms import MessagesOnly, private

from .models import MAX_SPECIMENS, REASON_MAX, SOURCE_LIMIT, ClosingOutcome, PortalOrder
from .services import MOST_CONTAINERS

SPECIMENS_PREFIX = "specimen"


def _limit(name):
    return PortalOrder._meta.get_field(name).max_length


class OrderForm(GroupedForm, StyledForm, forms.Form):
    patient_information_fields = (
        "family_name",
        "given_names",
        "birth_date",
        "patient_identifier",
        "submitter_reference",
    )
    groups = (
        (
            "Patient",
            (
                ("family_name", "col-md-6"),
                ("given_names", "col-md-6"),
                ("birth_date", "col-md-4"),
                ("sex", "col-md-4"),
                ("patient_identifier", "col-md-4"),
            ),
        ),
        (
            "Request",
            (
                ("requested_examination", "col-12"),
                ("site", "col-md-6"),
                ("submitter_reference", "col-md-6"),
            ),
        ),
        ("Collection", (("collected_on", "col-md-6"), ("collected_time", "col-md-6"))),
        (
            "Clinical information",
            (
                ("clinical_history", "col-12"),
                ("clinical_diagnosis", "col-12"),
                ("diagnosis_codes", "col-12"),
            ),
        ),
    )

    submission_id = forms.UUIDField(widget=forms.HiddenInput)
    family_name = forms.CharField(label="Family name", max_length=_limit("family_name"))
    given_names = forms.CharField(
        label="Given names", required=False, max_length=_limit("given_names")
    )
    birth_date = forms.DateField(
        label="Date of birth",
        required=False,
        widget=DATE,
        help_text="If it is not known, leave it empty and give your patient number.",
    )
    sex = forms.ModelChoiceField(queryset=offered_sex_values(), empty_label=None)
    patient_identifier = forms.CharField(
        label="Your patient number",
        required=False,
        max_length=_limit("patient_identifier"),
        help_text="The number your organization gives this patient.",
    )
    requested_examination = forms.CharField(
        label="Examination requested",
        max_length=_limit("requested_examination"),
        help_text="What you ask the laboratory to do, for example histologic examination.",
    )
    site = forms.ModelChoiceField(
        queryset=ClientSite.objects.none(),
        help_text="Where the specimens come from.",
    )
    submitter_reference = forms.CharField(
        label="Your reference",
        required=False,
        max_length=_limit("submitter_reference"),
        help_text="Your own number for this request, if you use one.",
    )
    collected_on = forms.DateField(label="Collection date", widget=DATE)
    collected_time = forms.TimeField(
        label="Collection time",
        required=False,
        input_formats=["%H:%M", "%H:%M:%S"],
        widget=forms.TextInput(
            attrs={"inputmode": "numeric", "placeholder": "HH:MM", "autocomplete": "off"}
        ),
        help_text="In the laboratory's time (24-hour HH:MM), where you know it.",
    )
    clinical_history = forms.CharField(
        label="Clinical history",
        required=False,
        max_length=_limit("clinical_history"),
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text="Do not repeat the patient's name or identifiers here.",
    )
    clinical_diagnosis = forms.CharField(
        label="Clinical diagnosis",
        required=False,
        max_length=_limit("clinical_diagnosis"),
        widget=forms.Textarea(attrs={"rows": 2, "autocomplete": "off"}),
        help_text="Do not repeat the patient's name or identifiers here.",
    )
    diagnosis_codes = forms.CharField(
        label="Diagnosis codes",
        required=False,
        max_length=_limit("diagnosis_codes"),
        help_text="As you write them. They are not checked against any code set.",
    )

    def __init__(self, *args, right, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.patient_information_fields:
            private(self.fields[name].widget)
        self.fields["sex"].queryset = offered_sex_values()
        site = self.fields["site"]
        site.queryset = right.sites.order_by("name", "pk")
        site.required = not right.without_site
        site.label_from_instance = lambda place: place.name
        site.empty_label = "No site" if right.without_site else "Choose a site"
        if not self.is_bound:
            unknown = unknown_sex_value()
            self.initial.setdefault("submission_id", uuid.uuid4())
            self.initial.setdefault("sex", unknown.pk if unknown else None)

    def details(self):
        """The order's details for portal_orders.services.submit_order."""
        data = dict(self.cleaned_data)
        site = data.pop("site")
        return {**data, "sex": data["sex"].pk, "site": site.pk if site else None}


class SpecimenForm(StyledForm, forms.Form):
    source = forms.CharField(
        max_length=SOURCE_LIMIT,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
        help_text="Where it was taken and how, for example skin of left forearm, shave biopsy.",
    )
    laterality = forms.ChoiceField(required=False, choices=[("", "Not given"), *Laterality.choices])
    containers = forms.IntegerField(min_value=1, max_value=MOST_CONTAINERS, initial=1)


class BaseSpecimens(forms.BaseFormSet):
    def clean(self):
        super().clean()
        later = False
        for form in reversed(self.forms):
            if form.has_changed():
                later = True
            elif later:
                form.add_error("source", "Complete this specimen before the next one.")
        if not later:
            raise forms.ValidationError("List at least one specimen.")

    def rows(self):
        """The specimens filled in, for submit_order: an unused last row is left out."""
        return [form.cleaned_data for form in self.forms if form.has_changed()]


Specimens = forms.formset_factory(
    SpecimenForm,
    formset=BaseSpecimens,
    extra=0,
    min_num=1,
    max_num=MAX_SPECIMENS,
    validate_max=True,
    absolute_max=MAX_SPECIMENS,
)


# The columns the portal's list sorts by, and the staff list's.
PORTAL_COLUMNS = {
    "number": "pk",
    "patient": ("family_name", "given_names"),
    "reference": "submitter_reference",
    "collected": "collected_on",
    "submitted": ("submitted_at", "pk"),
}


class PortalOrderFilter(MessagesOnly, SearchFilter):
    """The portal list's search, sent by POST: it can hold a patient's name."""

    patient_information_fields = ("q",)
    page = forms.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    per_page = forms.TypedChoiceField(
        required=False, choices=[(size, size) for size in PAGE_SIZES], coerce=int
    )
    sort = forms.CharField(required=False, max_length=32)
    current_sort = forms.CharField(required=False, max_length=32)

    def clean(self):
        data = super().clean()
        order = data.get("sort") or data.get("current_sort") or "-submitted"
        if order.removeprefix("-") not in PORTAL_COLUMNS:
            self.add_error("sort", "Choose a column shown on this page.")
        else:
            data["sort"] = order
        return data


class StaffOrderFilter(SearchFilter):
    date_ranges = ("submitted",)

    client = forms.ModelChoiceField(
        queryset=Client.objects.all(),
        widget=RemoteSelect("clients"),
        required=False,
        empty_label="Any organization",
        label="Client organization",
    )
    case = forms.ChoiceField(
        required=False,
        choices=[
            ("", "Any"),
            ("none", "Not accessioned"),
            ("some", "Accessioned"),
            ("closed", "Closed"),
        ],
        label="Case",
    )
    limit = forms.ChoiceField(
        label="Time since collection",
        required=False,
        choices=(("", "Any"), ("over", "Past the limit")),
    )
    submitted_from = forms.DateField(required=False, label="Submitted from", widget=DATE)
    submitted_to = forms.DateField(required=False, label="Submitted to", widget=DATE)

    def __init__(self, *args, cutoff, **kwargs):
        super().__init__(*args, **kwargs)
        self.cutoff = cutoff

    def clean_limit(self):
        value = self.cleaned_data["limit"]
        if value and self.cutoff is None:
            raise forms.ValidationError("The laboratory has not set a limit for portal orders.")
        return value


def _reason(help_text):
    return forms.CharField(
        label="Reason",
        max_length=REASON_MAX,
        help_text=f"{help_text} The practice does not see it. {NARRATIVE_HELP}",
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class CloseForm(StyledForm, forms.Form):
    """Closing an order (portal_orders.closing.close_order)."""

    # The latest closing the page showed, and the replacement it showed the details of.
    seen = forms.IntegerField(required=False, widget=forms.HiddenInput)
    shown = forms.CharField(required=False, widget=forms.HiddenInput)
    outcome = forms.ChoiceField(
        label="Why it is closed",
        choices=ClosingOutcome.choices,
        widget=forms.RadioSelect,
        help_text="The practice sees Withdrawn or Replaced on its order, with the date.",
    )
    replacement = forms.CharField(
        label="Request number of the replacement",
        required=False,
        max_length=20,
        help_text="Only for an order replaced by another one, for example RQ-000123.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    reason = _reason("How the laboratory learned of it, for example a call from the practice.")


class ReopenForm(StyledForm, forms.Form):
    """Reopening a closed order (portal_orders.closing.reopen_order)."""

    seen = forms.IntegerField(widget=forms.HiddenInput)
    reason = _reason("Why the order can be accessioned after all.")


class LinkForm(StyledForm, forms.Form):
    """Linking an order to a case accessioned without it (portal_orders.linking.link_case)."""

    # The evidence of the case the page showed beside the order (linking.evidence).
    shown = forms.CharField(required=False, widget=forms.HiddenInput)
    case_number = forms.CharField(
        label="Case number",
        max_length=20,
        error_messages={"required": "Enter the case number."},
        help_text="The case the specimens were accessioned under.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    compared = forms.BooleanField(
        label="I compared the patient and the specimens with the order",
        error_messages={
            "required": "Compare the patient and the specimens with the order, then select this."
        },
        help_text="If the order belongs to another case, do not link it.",
    )
    reason = _reason(
        "Why the case was accessioned without the order. For a signed-out case, also name what "
        "differs, such as the date of birth, and never the values."
    )


class UnlinkForm(StyledForm, forms.Form):
    """Removing a link made afterwards (portal_orders.linking.unlink_case)."""

    seen = forms.IntegerField(widget=forms.HiddenInput)
    reason = _reason("How the laboratory learned that the order belongs to another case.")
