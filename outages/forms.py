"""Forms of the outage receipt pages, and the accessioning form of a case started from a receipt."""

from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils import timezone

from cases.days import laboratory_zone
from cases.forms import LabTimeField
from cases.models import NARRATIVE_HELP
from core.forms import GroupedForm, SearchFilter, StaffChoiceField, StyledForm
from core.lookups import RemoteSelect, role_holders

from .models import NUMBER_MAX, REASON_MAX
from .selectors import STATUSES

NUMBER_HELP = (
    "The number written on the paper log and the containers, for example T-014. Never a patient's "
    "name or identifier."
)
PLAIN = {"autocomplete": "off", "spellcheck": "false"}


def _reason(help_text, required=True):
    return forms.CharField(
        label="Reason",
        required=required,
        max_length=REASON_MAX,
        help_text=f"{help_text} {NARRATIVE_HELP}",
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class RevisionForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)


class OutageForm(GroupedForm, StyledForm, forms.Form):
    groups = (("Paper log", (("started_at", "col-md-6"), ("ended_at", "col-md-6"))),)

    started_at = LabTimeField(
        label="Paper log started",
        help_text="When staff began writing receipts on paper, in the laboratory's time.",
    )
    ended_at = LabTimeField(
        label="Paper log ended",
        help_text="When staff stopped writing receipts on paper. Every receipt on the list was "
        "received in this period.",
    )


class OutageCorrectForm(OutageForm, RevisionForm):
    groups = (*OutageForm.groups, ("Change record", (("reason", "col-12"),)))

    reason = _reason("Why the period changes.")


class CloseForm(RevisionForm):
    paper_total = forms.IntegerField(
        label="Receipts on the paper log",
        min_value=0,
        max_value=2**31 - 1,
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off"}),
        help_text="Count them on the paper itself. The list closes only when both counts agree.",
    )


class ReopenForm(RevisionForm):
    reason = _reason("Why the list needs a change after it was closed.")


class ReceiptForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        (
            "Paper receipt",
            (("number", "col-md-6"), ("received_by", "col-md-6"), ("received_at", "col-md-6")),
        ),
        ("Case", (("case_number", "col-md-6"),)),
    )

    number = forms.CharField(
        label="Temporary number",
        max_length=NUMBER_MAX,
        help_text=NUMBER_HELP,
        widget=forms.TextInput(attrs=PLAIN),
    )
    received_by = StaffChoiceField(
        queryset=role_holders(),
        widget=RemoteSelect("role-holders"),
        label="Received by",
        empty_label="Choose who received them",
        help_text="The person who took the specimens in, as the paper log says.",
    )
    received_at = LabTimeField(
        label="Received",
        help_text="When the specimens arrived, as the paper log says, in the laboratory's time.",
    )
    case_number = forms.CharField(
        label="Case number",
        required=False,
        max_length=20,
        help_text="If the case is already accessioned, for example S26-000123. Leave blank to "
        "match or accession it later.",
        widget=forms.TextInput(attrs=PLAIN),
    )

    def details(self):
        data = self.cleaned_data
        return {
            "number": data["number"],
            "received_by": data["received_by"].pk,
            "received_at": data["received_at"],
        }


class ReceiptCorrectForm(ReceiptForm, RevisionForm):
    groups = (ReceiptForm.groups[0], ("Change record", (("reason", "col-12"),)))

    case_number = None
    reason = _reason("Why the entry changes.")

    def __init__(self, *args, receiver_id, **kwargs):
        super().__init__(*args, **kwargs)
        # The person recorded stays a choice after leaving the laboratory's roles.
        self.fields["received_by"].queryset = get_user_model().objects.filter(
            Q(pk__in=role_holders().values("pk")) | Q(pk=receiver_id)
        )


class MatchForm(RevisionForm):
    case_number = forms.CharField(
        label="Case number",
        required=False,
        max_length=20,
        help_text="The full case number, for example S26-000123.",
        widget=forms.TextInput(attrs=PLAIN),
    )
    reason = _reason("Why the earlier result was wrong. The earlier result stays on record.")

    def __init__(self, *args, first, **kwargs):
        super().__init__(*args, **kwargs)
        if first:
            del self.fields["reason"]
        else:
            self.fields[
                "case_number"
            ].help_text += (
                " Leave blank when the right case is not known yet: the receipt is then unmatched."
            )


class ConfirmForm(RevisionForm):
    conflicts = forms.CharField(widget=forms.HiddenInput)
    reason = _reason("Why the match is right although it conflicts.")


class WithoutCaseForm(RevisionForm):
    on_log = forms.TypedChoiceField(
        label="Why there is no case",
        coerce=lambda value: value == "yes",
        choices=(
            ("yes", "On the paper log, and no case is needed"),
            ("no", "Entered by mistake: not on the paper log"),
        ),
        widget=forms.RadioSelect,
        help_text="A receipt entered by mistake stays on record and is left out of the total.",
    )
    reason = _reason("What happened to the specimens, or how the mistake was made.")


class OutageFilter(SearchFilter):
    state = forms.ChoiceField(
        label="Status",
        required=False,
        choices=(("", "All statuses"), ("open", "Open"), ("closed", "Closed")),
    )


class ReceiptFilter(SearchFilter):
    status = forms.ChoiceField(
        label="Status", required=False, choices=(("", "All statuses"), *STATUSES)
    )


def receipt_intake(form_class, receipt):
    """`form_class`, an accessioning form, with who received the specimens and when taken from
    the paper receipt and not editable: a mistake there is corrected on the receipt."""
    fixed = {
        "received_by": receipt.received_by_id,
        "received_at": timezone.localtime(receipt.received_at, laboratory_zone()),
    }

    class ReceiptIntakeForm(form_class):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            # The person the paper names, also after leaving the laboratory's roles.
            self.fields["received_by"].queryset = get_user_model().objects.filter(
                pk=receipt.received_by_id
            )
            for name, value in fixed.items():
                self.fields[name].disabled = True
                self.fields[name].help_text = "From the paper receipt. Correct it there."
                self.initial[name] = value

    return ReceiptIntakeForm
