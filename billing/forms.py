"""The Bill-to and coverage form of a case. Its fields that hold patient information
(billing.models.MARKED) are on the form only for an account holding Can view patient information,
and are never kept as typing (accounts.kept, `patient_information_fields`)."""

from django import forms

from cases.forms import DATE
from catalog.models import Procedure, Stain
from core.forms import REASON_HELP, GroupedForm, SearchFilter, StyledForm

from .models import (
    CODE_MAX,
    COMPONENT_MAX,
    DESCRIPTION_MAX,
    EDITABLE,
    MARKED,
    NUMBER_MAX,
    REASON_MAX,
    TEXT_MAX,
    UNITS_MAX,
    BillTo,
    ChargeEvent,
    LineState,
)

NOT_FOR_TEXT = "As on the requisition."
SUBSCRIBER_HELP = "The person who holds the coverage, as on the requisition."
RELATIONSHIP_HELP = "As the requisition gives it, such as Self, Spouse or Child."


def _coverage(prefix=""):
    return {
        f"{prefix}payer": forms.CharField(
            label="Payer", max_length=TEXT_MAX, required=False, help_text=NOT_FOR_TEXT
        ),
        f"{prefix}member_number": forms.CharField(
            label="Member number", max_length=NUMBER_MAX, required=False
        ),
        f"{prefix}group_number": forms.CharField(
            label="Group number", max_length=NUMBER_MAX, required=False
        ),
        f"{prefix}subscriber_name": forms.CharField(
            label="Subscriber", max_length=TEXT_MAX, required=False, help_text=SUBSCRIBER_HELP
        ),
        f"{prefix}subscriber_relationship": forms.CharField(
            label="Subscriber's relationship to the patient",
            max_length=NUMBER_MAX,
            required=False,
            help_text=RELATIONSHIP_HELP,
        ),
        f"{prefix}effective_from": forms.DateField(
            label="Effective from", required=False, widget=DATE
        ),
        f"{prefix}effective_to": forms.DateField(label="Effective to", required=False, widget=DATE),
    }


def _layout(prefix=""):
    return (
        (f"{prefix}payer", "col-md-6"),
        (f"{prefix}group_number", "col-md-6"),
        (f"{prefix}member_number", "col-md-6"),
        (f"{prefix}subscriber_name", "col-md-6"),
        (f"{prefix}subscriber_relationship", "col-md-6"),
        (f"{prefix}effective_from", "col-md-3"),
        (f"{prefix}effective_to", "col-md-3"),
    )


# The coverage fields, once for the primary coverage and once for the secondary.
CoverageFields = type("CoverageFields", (forms.Form,), {**_coverage(), **_coverage("secondary_")})


class DetailsForm(GroupedForm, StyledForm, CoverageFields):
    groups = (
        ("Who to bill", (("bill_to", "col-md-6"), ("bill_to_other", "col-md-6"))),
        ("Primary coverage", _layout()),
        ("Secondary coverage", _layout("secondary_")),
        ("Authorization", (("authorization_reference", "col-md-6"),)),
        ("Change record", (("reason", "col-12"),)),
    )
    patient_information_fields = MARKED

    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    bill_to = forms.ChoiceField(
        label="Bill to",
        required=False,
        choices=[("", "Not recorded"), *BillTo.choices],
        widget=forms.RadioSelect,
        help_text="Other: the laboratory's own option, named beside it.",
    )
    bill_to_other = forms.CharField(
        label="Other bill-to party",
        max_length=NUMBER_MAX,
        required=False,
        help_text="Only with Other.",
    )
    authorization_reference = forms.CharField(
        label="Authorization reference",
        max_length=NUMBER_MAX,
        required=False,
        help_text="The payer's reference for an authorization, as on the requisition.",
    )
    reason = forms.CharField(
        label="Reason for change",
        required=False,
        help_text=f"Needed to change recorded details. {REASON_HELP}",
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, viewer, **kwargs):
        """`viewer`: whether the account holds Can view patient information. Without it the
        marked fields are left off, and a save keeps their stored values."""
        super().__init__(*args, **kwargs)
        self.viewer = viewer
        if not viewer:
            for name in MARKED:
                del self.fields[name]

    def details(self):
        """The fields to save: every editable field on the form."""
        return {name: self.cleaned_data[name] for name in EDITABLE if name in self.fields}


# --- Charge rules and charge lines --------------------------------------------------------------

CODE_HELP = "The laboratory's own charge code, as its billing system knows it."
COMPONENT_HELP = "Optional. The part of the charge where the billing system splits one, such as "
COMPONENT_HELP += "technical or professional."
LINE_REASON_HELP = "Why the line is needed. Leave out patient names and identifiers."
VOID_REASON_HELP = "Why the charge does not apply. Leave out patient names and identifiers."


class RuleForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("Charged for", (("event", "col-md-6"), ("stain", "col-md-6"), ("procedure", "col-md-6"))),
        (
            "Charge",
            (
                ("code", "col-md-4"),
                ("description", "col-md-8"),
                ("units", "col-md-4"),
                ("component", "col-md-8"),
            ),
        ),
    )

    event = forms.ChoiceField(
        label="Charged for",
        choices=[("", "Choose what the rule charges for"), *ChargeEvent.choices],
        help_text="Each item of a case the rule finds gets a line: each part grossed, block, "
        "slide, slide of the stain, part obtained by the procedure, or the case once signed out. "
        "It never changes once saved.",
    )
    stain = forms.ModelChoiceField(
        label="Stain",
        required=False,
        queryset=Stain.objects.filter(is_active=True).order_by("name", "pk"),
        empty_label="Choose a stain",
        help_text="For a stain rule only: each slide of this stain.",
    )
    procedure = forms.ModelChoiceField(
        label="Procedure",
        required=False,
        queryset=Procedure.objects.filter(is_active=True).order_by("name", "pk"),
        empty_label="Choose a procedure",
        help_text="For a procedure rule only: each part obtained by this procedure.",
    )
    code = forms.CharField(label="Code", max_length=CODE_MAX, help_text=CODE_HELP)
    description = forms.CharField(label="Description", max_length=DESCRIPTION_MAX)
    units = forms.IntegerField(
        label="Units", min_value=1, max_value=UNITS_MAX, initial=1, help_text="For each item."
    )
    component = forms.CharField(
        label="Component", max_length=COMPONENT_MAX, required=False, help_text=COMPONENT_HELP
    )

    def clean(self):
        data = super().clean()
        event = data.get("event")
        if event == ChargeEvent.STAIN and not data.get("stain"):
            self.add_error("stain", "Choose the stain.")
        if event == ChargeEvent.PROCEDURE and not data.get("procedure"):
            self.add_error("procedure", "Choose the procedure.")
        if event != ChargeEvent.STAIN:
            data["stain"] = None
        if event != ChargeEvent.PROCEDURE:
            data["procedure"] = None
        return data


class RuleEditForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        (
            "Charge",
            (
                ("code", "col-md-4"),
                ("description", "col-md-8"),
                ("units", "col-md-4"),
                ("component", "col-md-8"),
            ),
        ),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    code = RuleForm.base_fields["code"]
    description = RuleForm.base_fields["description"]
    units = RuleForm.base_fields["units"]
    component = RuleForm.base_fields["component"]
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Clear to retire the rule: it then makes no new lines. Lines it made stay.",
    )
    reason = forms.CharField(
        label="Reason for change", help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2})
    )


class LineForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        (
            "Charge",
            (
                ("code", "col-md-4"),
                ("description", "col-md-8"),
                ("units", "col-md-4"),
                ("component", "col-md-8"),
                ("service_date", "col-md-4"),
            ),
        ),
        ("Reason", (("reason", "col-12"),)),
    )

    code = RuleForm.base_fields["code"]
    description = RuleForm.base_fields["description"]
    units = forms.IntegerField(label="Units", min_value=1, max_value=UNITS_MAX, initial=1)
    component = RuleForm.base_fields["component"]
    service_date = forms.DateField(
        label="Service date", widget=DATE, help_text="The day the work was done."
    )
    reason = forms.CharField(
        label="Reason for adding",
        max_length=REASON_MAX,
        help_text=LINE_REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class VoidForm(StyledForm, forms.Form):
    reason = forms.CharField(
        label="Reason for voiding",
        max_length=REASON_MAX,
        help_text=VOID_REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class ReviewLinesForm(forms.Form):
    """The lines a case's page showed to review, carried by its Mark reviewed button."""

    lines = forms.Field(widget=forms.MultipleHiddenInput)


class ExportForm(GroupedForm, StyledForm, forms.Form):
    groups = (("Service dates", (("period_from", "col-md-6"), ("period_to", "col-md-6"))),)

    period_from = forms.DateField(label="From", widget=DATE)
    period_to = forms.DateField(
        label="To", widget=DATE, help_text="Every ready line with a service date in the period."
    )

    def clean(self):
        data = super().clean()
        start, end = data.get("period_from"), data.get("period_to")
        if start and end and end < start:
            self.add_error("period_to", "End date must be on or after the start date.")
        return data


class ChargeLineFilter(SearchFilter):
    date_ranges = ("service",)

    state = forms.ChoiceField(
        label="State", required=False, choices=(("", "All states"), *LineState.choices)
    )
    service_from = forms.DateField(label="Service from", required=False, widget=DATE)
    service_to = forms.DateField(label="Service to", required=False, widget=DATE)


class ExportFilter(SearchFilter):
    pass
