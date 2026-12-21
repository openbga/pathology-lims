"""Forms of the archive pages."""

from django import forms

from cases.models import NARRATIVE_HELP
from catalog.models import CODE_MAX
from core.forms import REASON_HELP, GroupedForm, SearchFilter, StyledForm

from .models import METHOD_MAX, PARTY_MAX, PLACE_MAX, REASON_MAX, Box, Condition
from .selectors import DISPOSAL_STATUSES, LOAN_STATUSES

CODE_HELP = Box._meta.get_field("code").help_text
SCAN_HELP = "Scan or type the full identifier in uppercase, including hyphens. Press Enter."


def _place(label, help_text, required=True):
    return forms.CharField(
        label=label, max_length=PLACE_MAX, required=required, help_text=help_text
    )


class BoxForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("Box", (("code", "col-md-6"),)),
        ("Position", (("room", "col-12"), ("cabinet", "col-md-6"), ("drawer", "col-md-6"))),
    )

    code = forms.CharField(label="Box code", max_length=CODE_MAX, help_text=CODE_HELP)
    room = _place("Room", "The room the box is kept in, as the laboratory names it.")
    cabinet = _place("Cabinet", "The cabinet, rack or shelf unit in that room.")
    drawer = _place("Drawer", "Optional. The drawer or shelf within the cabinet.", required=False)


class MoveForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("New position", (("room", "col-12"), ("cabinet", "col-md-6"), ("drawer", "col-md-6"))),
        ("Change record", (("reason", "col-12"),)),
    )

    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    room = BoxForm.base_fields["room"]
    cabinet = BoxForm.base_fields["cabinet"]
    drawer = BoxForm.base_fields["drawer"]
    reason = forms.CharField(
        label="Reason for move",
        max_length=REASON_MAX,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class ScanForm(StyledForm, forms.Form):
    # No maxlength: a longer, invalid scan must not become a shorter valid one in the browser.
    identifier = forms.CharField(
        label="Identifier",
        strip=False,
        help_text=SCAN_HELP,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "off",
                "autofocus": True,
                "autocorrect": "off",
                "spellcheck": "false",
            }
        ),
    )


class RemoveForm(StyledForm, forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=REASON_MAX,
        help_text=f"Why the item leaves the box, for example filed in error. {NARRATIVE_HELP}",
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class BoxFilter(SearchFilter):
    pass


# --- Loans and retrievals -----------------------------------------------------------------------

DATE_WIDGET = {"type": "date"}
PERSON_HELP = (
    "A person or an organization, as they asked. Never a patient's name: patients' own requests "
    "follow the laboratory's process. Shown on the loan's page; kept out of the change history."
)


def _date(label, help_text):
    return forms.DateField(
        label=label,
        help_text=help_text,
        widget=forms.DateInput(attrs=DATE_WIDGET, format="%Y-%m-%d"),
    )


def _narrative(label, help_text, rows=3):
    return forms.CharField(
        label=label,
        max_length=REASON_MAX,
        help_text=help_text,
        widget=forms.Textarea(attrs={"rows": rows}),
    )


class RequestForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("Case", (("case_number", "col-md-6"),)),
        (
            "Request",
            (("requester", "col-md-6"), ("needed_by", "col-md-6"), ("purpose", "col-12")),
        ),
    )

    case_number = forms.CharField(
        label="Case number",
        max_length=CODE_MAX,
        help_text="The full case number, for example S26-000123. The loan is for this case's "
        "blocks and slides.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    requester = forms.CharField(label="Requested by", max_length=PARTY_MAX, help_text=PERSON_HELP)
    needed_by = _date("Needed by", "The date the requester needs the material.")
    purpose = _narrative(
        "Purpose",
        "Why the material is requested, for example a second opinion or a tumor board. Shown on "
        "the loan's page; kept out of the change history. Leave patient names and identifiers "
        "out.",
    )


class AuthorizeForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("Loan", (("borrower", "col-md-6"), ("due_on", "col-md-6"), ("authorization", "col-12"))),
    )

    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    borrower = forms.CharField(
        label="Borrower",
        max_length=PARTY_MAX,
        help_text="Who receives the material: a person or an organization, never a patient's "
        "name. Shown on the loan's page; kept out of the change history.",
    )
    due_on = _date("Return by", "The date the material is due back. After it, the loan is overdue.")
    authorization = _narrative(
        "Written authorization",
        "Who authorized the loan in writing and where that document is kept, for example the "
        "signed request form's date and file. Shown on the loan's page; kept out of the change "
        "history.",
    )


class CancelForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = _narrative(
        "Reason",
        f"Why the request is cancelled, for example withdrawn by the requester. {NARRATIVE_HELP}",
    )


class ReturnForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("Condition on return", (("condition", "col-12"), ("note", "col-12"))),
        ("Item", (("identifier", "col-md-6"),)),
    )

    # The scan field without autofocus: the condition is chosen before the scan submits the form.
    identifier = forms.CharField(
        label="Identifier",
        strip=False,
        help_text=SCAN_HELP,
        widget=forms.TextInput(
            attrs={"autocomplete": "off", "autocorrect": "off", "spellcheck": "false"}
        ),
    )
    condition = forms.ChoiceField(
        label="Condition",
        choices=Condition.choices,
        initial=Condition.AS_SENT,
        widget=forms.RadioSelect,
    )
    note = forms.CharField(
        label="Note",
        required=False,
        max_length=REASON_MAX,
        help_text=f"Required unless the item came back as sent: what is damaged or used up. "
        f"{NARRATIVE_HELP}",
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class LoanFilter(SearchFilter):
    status = forms.ChoiceField(
        label="Status", required=False, choices=(("", "All statuses"), *LOAN_STATUSES)
    )
    ahead = forms.ChoiceField(
        label="Priority order",
        required=False,
        choices=(("", "Any priority order"), ("yes", "Ahead of the default priority")),
    )


# --- Disposal -----------------------------------------------------------------------------------


class DisposalAuthorizeForm(GroupedForm, StyledForm, forms.Form):
    """The method and the cases of a disposal: `due` are the archive.due.DueCase rows offered,
    each chosen at first."""

    groups = (("Disposal", (("method", "col-12"),)), ("Cases", (("cases", "col-12"),)))

    method = forms.CharField(
        label="Method",
        max_length=METHOD_MAX,
        help_text="How the material is disposed of, as the laboratory records it, for example "
        "incineration by the clinical waste contractor.",
    )
    cases = forms.TypedMultipleChoiceField(
        label="Cases",
        coerce=int,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text="Every block and slide due on each case chosen is included. Clear a case to "
        "keep its material for now.",
        error_messages={"required": "Choose at least one case."},
    )

    def __init__(self, *args, due=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["cases"].choices = [(case.case_id, due_label(case)) for case in due]
        if not self.is_bound:
            self.initial["cases"] = [case.case_id for case in due]


def due_label(case):
    """ "S26-000123: 2 blocks, 3 slides, kept until 2026-01-02"."""
    counts = [
        f"{count} {noun}{'' if count == 1 else 's'}"
        for count, noun in ((case.blocks, "block"), (case.slides, "slide"))
        if count
    ]
    return f"{case.number}: {', '.join(counts)}, kept until {case.retain_until:%Y-%m-%d}"


class DisposalRecordForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    disposed_on = _date(
        "Disposed of on",
        "The day you disposed of the material: today or earlier, not before the disposal was "
        "authorized.",
    )


class DisposalCancelForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = _narrative(
        "Reason",
        f"Why the disposal is cancelled, for example a records request arrived. Its blocks and "
        f"slides can then be authorized again. {NARRATIVE_HELP}",
    )


class DisposalFilter(SearchFilter):
    status = forms.ChoiceField(
        label="Status", required=False, choices=(("", "All statuses"), *DISPOSAL_STATUSES)
    )


class DueFilter(SearchFilter):
    pass
