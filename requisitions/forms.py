"""Inputs for receipt and existing-case requisition follow-up."""

from django import forms
from django.utils import timezone

from cases.days import laboratory_zone
from cases.forms import CaseForm, LabTimeField
from cases.models import NARRATIVE_HELP, designator_for
from cases.uploads import RequisitionFiles
from clients.models import ClientContact
from core.forms import StaffChoiceField, StyledForm
from core.lookups import RemoteSelect, role_holders

from .models import NOTE_LIMIT, REPORT_LIMIT, Method, Outcome, Result
from .selectors import available_contacts

ADMINISTRATIVE = "administrative"
HOLD = "hold"
FAILURE = "failure"


def narrative(label, *, required=True, help_text=NARRATIVE_HELP, limit=NOTE_LIMIT):
    return forms.CharField(
        label=label,
        required=required,
        help_text=help_text,
        max_length=limit,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
    )


def date_and_time(label, *, required=True, help_text=""):
    # The same wall clock and repeated-hour handling as receipt, with seconds available.
    return LabTimeField(
        required=required,
        label=label,
        help_text=help_text,
        widget=forms.DateTimeInput(
            attrs={"type": "datetime-local", "step": "1"}, format="%Y-%m-%dT%H:%M:%S"
        ),
    )


class DeficiencyFields(forms.Form):
    deficiency_reason = forms.ChoiceField(
        label="Deficiency reason",
        error_messages={"invalid_choice": "Choose an active reason and review its wording."},
        help_text="The wording from the laboratory's list may be shown to the client.",
    )
    deficiency_part = forms.TypedChoiceField(
        coerce=int, empty_value=None, required=False, label="Affected material"
    )
    deficiency_kind = forms.ChoiceField(
        label="Type of deficiency",
        choices=(
            ("", "Choose a type"),
            (ADMINISTRATIVE, "Administrative follow-up without a hold"),
            (HOLD, "Hold pending a decision"),
            (FAILURE, "Hold for failed specimen criteria"),
        ),
        help_text="A hold stops grossing and adding blocks for affected parts, and stops sign-out.",
    )
    deficiency_note = narrative(
        "Internal note",
        help_text="Kept as written in staff history. Leave out the patient's name and identifiers.",
    )

    def __init__(self, *args, reasons=(), part_choices=(), optional=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["deficiency_reason"].choices = [
            ("", "No deficiency" if optional else "Choose a reason"),
            *((f"{row.pk}:{row.revision}", row.name) for row in reasons),
        ]
        self.fields["deficiency_part"].choices = [("", "Whole case"), *part_choices]
        if optional:
            for name in ("deficiency_reason", "deficiency_kind", "deficiency_note"):
                self.fields[name].required = False

    def clean(self):
        data = super().clean()
        names = ("deficiency_reason", "deficiency_kind", "deficiency_note")
        if any(data.get(name) or name in self.errors for name in (*names, "deficiency_part")):
            for name in names:
                if not data.get(name) and name not in self.errors:
                    self.add_error(name, "This field is required when you record a deficiency.")
        return data

    def deficiency_values(self, part_key):
        data = self.cleaned_data
        if not data.get("deficiency_reason"):
            return None
        reason_id, revision = data["deficiency_reason"].split(":")
        kind = data["deficiency_kind"]
        return {
            "reason_id": int(reason_id),
            "reason_revision": int(revision),
            "holding": kind != ADMINISTRATIVE,
            "specimen_failure": kind == FAILURE,
            "note": data["deficiency_note"],
            part_key: data["deficiency_part"],
        }


class IntakeForm(CaseForm, DeficiencyFields):
    oral_requested_at = date_and_time(
        "Oral request time",
        required=False,
        help_text="Enter the actual date and time if this was an oral request. Attach its written "
        "authorization separately from any requisition scan after accessioning.",
    )

    def __init__(self, *args, part_count, **kwargs):
        part_choices = [
            (index, f"Part {designator_for(index)}") for index in range(1, part_count + 1)
        ]
        super().__init__(*args, part_choices=part_choices, optional=True, **kwargs)

    def details(self):
        return {
            **super().details(),
            "deficiency": self.deficiency_values("part_sequence"),
            "oral_requested_at": self.cleaned_data["oral_requested_at"],
        }


class ActionForm(forms.Form):
    shown = forms.CharField(widget=forms.HiddenInput, max_length=255)


class RaiseForm(StyledForm, DeficiencyFields, ActionForm):
    pass


class ContactChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, contact):
        return contact.name


NOW = "now"
EARLIER = "earlier"


class ContactForm(StyledForm, ActionForm):
    staff_id = StaffChoiceField(
        label="Staff participant",
        empty_label="Choose a staff member",
        widget=RemoteSelect("role-holders"),
    )
    method = forms.ChoiceField(label="Method", choices=[("", "Choose a method"), *Method.choices])
    result = forms.ChoiceField(label="Result")
    client_contact_id = ContactChoiceField(
        queryset=ClientContact.objects.none(),
        label="Client participant",
        empty_label="No client reached",
        required=False,
        widget=forms.Select(attrs={"autocomplete": "off"}),
        help_text="Choose the contact you reached from this case's client organization and site.",
    )
    when = forms.ChoiceField(
        label="When", choices=((NOW, "Now"), (EARLIER, "Earlier")), initial=NOW
    )
    occurred_at = date_and_time(
        "Earlier contact time",
        required=False,
        help_text="For an earlier contact, enter the actual laboratory date and time with seconds.",
    )

    def __init__(self, *args, actor, case_id, confirm_relabel, **kwargs):
        super().__init__(*args, **kwargs)
        staff = self.fields["staff_id"]
        staff.queryset = role_holders()
        staff.initial = actor.pk
        contact = self.fields["client_contact_id"]
        contact.queryset = available_contacts(actor, case_id)
        choices = Result.choices if confirm_relabel else Result.choices[:-1]
        self.fields["result"].choices = [("", "Choose a result"), *choices]
        if confirm_relabel:
            when = self.fields["when"]
            when.choices = [("", "Choose when"), *when.choices]

    def clean(self):
        data = super().clean()
        contact = data.get("client_contact_id")
        if "client_contact_id" not in self.errors:
            if data.get("result") in (Result.REACHED, Result.CONFIRMED) and not contact:
                self.add_error("client_contact_id", "Choose the client contact you reached.")
            if data.get("result") == Result.ATTEMPTED and contact:
                self.add_error("client_contact_id", "Leave this blank for an attempt.")
        if "occurred_at" not in self.errors:
            if data.get("when") == EARLIER and not data.get("occurred_at"):
                self.add_error("occurred_at", "Enter the earlier contact's date and time.")
            if data.get("when") == NOW and data.get("occurred_at"):
                self.add_error("when", "Choose Earlier to use the time you entered.")
        return data

    def service_values(self):
        data = self.cleaned_data
        return {
            "staff_id": data["staff_id"].pk,
            "client_contact_id": data["client_contact_id"].pk
            if data["client_contact_id"]
            else None,
            "method": data["method"],
            "result": data["result"],
            "occurred_at": data["occurred_at"] if data["when"] == EARLIER else None,
        }


class DecisionForm(StyledForm, ActionForm):
    outcome = forms.ChoiceField(label="Decision")
    note = narrative("Decision note")
    condition = narrative(
        "Condition for the report",
        required=False,
        limit=REPORT_LIMIT,
        help_text="Describe the specimen's condition without names or identifiers.",
    )
    disposition = narrative(
        "Disposition for the report",
        required=False,
        limit=REPORT_LIMIT,
        help_text="Describe what the laboratory decided to do without names or identifiers.",
    )
    confirmation_id = forms.TypedChoiceField(
        coerce=int,
        empty_value=None,
        required=False,
        label="Client confirmation",
        help_text="Required for relabelling. The recorded label as received stays in the history.",
    )
    reviewed_material = forms.BooleanField(
        required=False,
        label="I reviewed the grossing, blocks and slides listed above",
        help_text="Confirm only when choosing Rejected.",
    )
    cancel = forms.BooleanField(
        required=False,
        label="Reject all remaining material and cancel this case",
        help_text="The decision note also records why you are cancelling the case.",
    )

    def __init__(
        self, *args, issue, material, terminal, receipt_corrections, results=False, **kwargs
    ):
        self.issue = issue
        super().__init__(*args, **kwargs)
        self.fields["outcome"].choices = [
            ("", "Choose a decision"),
            *(Outcome.choices if issue["holding"] else [(Outcome.ACCEPT, "Close follow-up")]),
        ]
        confirmation = self.fields["confirmation_id"]
        if receipt_corrections:
            confirmation.help_text = (
                "Relabelling needs confirmation for this issue since the last correction "
                "to any received item. Earlier confirmations stay in the case history."
            )
        confirmation.choices = [
            ("", "No confirmation selected"),
            *(
                (row["pk"], self._confirmation_label(row))
                for row in issue["contacts"]
                if row["result"] == Result.CONFIRMED
                and row["receipt_corrections"] == receipt_corrections
            ),
        ]
        if not issue["holding"]:
            for name in ("confirmation_id", "condition", "disposition"):
                self.fields[name].widget = forms.HiddenInput()
        if not material:
            self.fields["reviewed_material"].widget = forms.HiddenInput()
        elif results:
            self.fields["reviewed_material"].label = "I checked which tests above have a result"
        if not terminal:
            self.fields["cancel"].widget = forms.HiddenInput()

    @staticmethod
    def _confirmation_label(row):
        when = timezone.localtime(row["occurred_at"], laboratory_zone())
        return f"{row['client_name']} · {when:%Y-%m-%d %H:%M:%S %Z}"

    def clean(self):
        data = super().clean()
        outcome = data.get("outcome")
        if not outcome:
            return data
        if outcome == Outcome.RELABEL and not data.get("confirmation_id"):
            if "confirmation_id" not in self.errors:
                self.add_error(
                    "confirmation_id", "Choose the client's confirmation for this issue."
                )
        if self.issue["specimen_failure"] or outcome == Outcome.REJECT:
            for name in ("condition", "disposition"):
                if not data.get(name) and name not in self.errors:
                    self.add_error(name, "Give the wording to include on the report.")
        return data


class OralForm(StyledForm, ActionForm):
    requested_at = date_and_time("Oral request time")
    reason = narrative("Reason for recording the request now")


class AuthorizationForm(StyledForm, ActionForm):
    files = RequisitionFiles(
        label="Written authorization files",
        required=True,
        help_text="Attach the written or electronic authorization for this oral request. "
        "Leave the patient's name out of the filename.",
    )


class WithdrawalForm(StyledForm, ActionForm):
    reason = narrative("Reason for withdrawal")
    confirmed = forms.BooleanField(
        label="I checked the patient and the authorization to withdraw",
        error_messages={"required": "Check the patient and file before confirming withdrawal."},
    )
