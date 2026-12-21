"""The Bill-to and coverage form of a case. Its fields that hold patient information
(billing.models.MARKED) are on the form only for an account holding Can view patient information,
and are never kept as typing (accounts.kept, `patient_information_fields`)."""

from django import forms

from cases.forms import DATE
from core.forms import REASON_HELP, GroupedForm, StyledForm

from .models import EDITABLE, MARKED, NUMBER_MAX, TEXT_MAX, BillTo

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
