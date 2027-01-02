"""Forms of the sign-out pages: the worklist's and the unassigned list's filters, the forms that
assign, reassign and take a case, the diagnosis draft, and the second review's requests."""

from django import forms

from cases.turnaround import STATES as DUE_STATES
from catalog.models import CaseType, Priority
from core.forms import REASON_HELP, SearchFilter, StyledForm

from .models import (
    CLOSING_MAX,
    COMMENT_MAX,
    DIAGNOSIS_MAX,
    MAX_REASON,
    MICROSCOPIC_MAX,
    QUESTION_MAX,
    REPLY_MAX,
    ReviewAgreement,
    ReviewOutcome,
)
from .second_review import AGREEMENT_REQUIRED
from .selectors import GROUPS

GROUP_CHOICES = [("", "Any worklist stage"), *GROUPS.items()]


class ListFilter(SearchFilter):
    group = forms.ChoiceField(choices=GROUP_CHOICES, required=False, label="Stage")
    case_type = forms.ModelChoiceField(
        queryset=CaseType.objects.none(),
        required=False,
        empty_label="Any case type",
        label="Case type",
    )
    priority = forms.ModelChoiceField(
        queryset=Priority.objects.none(), required=False, empty_label="Any priority"
    )
    # As on the case list and the histology queues: the cases whose priority comes before the
    # default priority (catalog.selectors.ahead_of_default); the dashboards' ahead counts open it.
    ahead = forms.ChoiceField(
        required=False,
        choices=[("", "Any priority order"), ("yes", "Ahead of the default priority")],
        label="Priority order",
    )
    # As on the case list: cases past their due date, or due today (cases.turnaround).
    due = forms.ChoiceField(
        required=False, choices=[("", "Any due date"), *DUE_STATES], label="Due"
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Every type and priority, retired ones too: older cases name them.
        self.fields["case_type"].queryset = CaseType.objects.order_by("-is_active", "name", "pk")
        self.fields["priority"].queryset = Priority.objects.order_by(
            "-is_active", "position", "name", "pk"
        )


class OwnWorklistFilter(ListFilter):
    """A pathologist's own worklist."""


class WorklistFilter(ListFilter):
    """The worklist as those who assign read it: any pathologist's (signout.permissions)."""

    pathologist = forms.ModelChoiceField(
        queryset=None,
        required=False,
        empty_label="Choose a pathologist",
        label="Pathologist",
    )

    def __init__(self, *args, **kwargs):
        from .selectors import worklist_pathologists

        super().__init__(*args, **kwargs)
        field = self.fields["pathologist"]
        field.queryset = worklist_pathologists()
        field.label_from_instance = _account_label


def _account_label(user):
    """An account as a picker offers it: the name and the username, which tells apart two people
    of the same name, and whether the account is inactive."""
    name = " ".join(part for part in (user.first_name, user.last_name) if part)
    label = f"{name} ({user.username})" if name else user.username
    return label if user.is_active else f"{label}, inactive"


def freeze_choices(form, name):
    """Read a picker's choices now, inside the page's reading, so the page shows them as that
    reading has them (they would otherwise be read when the page is drawn)."""
    field = form.fields[name]
    field.choices = list(field.choices)


UnassignedFilter = ListFilter


REASON_FIELD_HELP = (
    "Why the case changes hands, for example leave, a specialty or a balanced workload. "
    f"{REASON_HELP} Do not repeat the patient's name or identifiers here."
)


class ClaimField(forms.IntegerField):
    """A claim the page wrote: ASCII digits only, as the page writes it (no sign, no decimal
    point, no other digits), within the database's range, so the form and the view read the same
    values as claims."""

    def to_python(self, value):
        if value in self.empty_values:
            return None
        text = str(value)
        if not (text.isascii() and text.isdigit() and len(text) <= 19):
            raise forms.ValidationError(self.error_messages["invalid"], code="invalid")
        return int(text)


class AssignmentForm(StyledForm, forms.Form):
    """`seen` is the case's current assignment the page showed (0: it showed none). The reason
    is asked only when the case has a pathologist (the view removes it otherwise)."""

    seen = ClaimField(widget=forms.HiddenInput, min_value=0, max_value=2**63 - 1)
    reason = forms.CharField(
        label="Reason for reassigning",
        max_length=MAX_REASON,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=REASON_FIELD_HELP,
    )

    def __init__(self, *args, reassigning=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not reassigning:
            del self.fields["reason"]


class PathologistField(forms.ModelChoiceField):
    """The pathologist chosen on the Assign form. It offers today's pathologists and gives the
    service the id posted, as a whole number in the database's range, without reading the
    account: signout.services decides under its locks whether that account may be given the case,
    and names it only when it holds the Pathologist role now or was the pathologist of a case the
    actor can read. A value that is not such an id gets the
    service's own generic refusal, so the form tells no account apart either."""

    def to_python(self, value):
        from .services import NOT_ACTIVE

        if value in self.empty_values:
            return None
        text = str(value)
        if not (text.isascii() and text.isdigit() and 1 <= len(text) <= 19):
            raise forms.ValidationError(NOT_ACTIVE, code="invalid_choice")
        number = int(text)
        if not 1 <= number <= 2**63 - 1:
            raise forms.ValidationError(NOT_ACTIVE, code="invalid_choice")
        return number

    def validate(self, value):
        forms.Field.validate(self, value)

    def has_changed(self, initial, data):
        return str(initial or "") != str(data or "")


class AssignForm(AssignmentForm):
    pathologist = PathologistField(
        queryset=None,
        label="Pathologist",
        empty_label="Choose a pathologist",
        help_text="Accounts that hold the Pathologist role.",
    )
    field_order = ["seen", "pathologist", "reason"]

    def __init__(self, *args, **kwargs):
        from .selectors import pathologists

        super().__init__(*args, **kwargs)
        field = self.fields["pathologist"]
        field.queryset = pathologists().order_by("first_name", "last_name", "username", "pk")
        field.label_from_instance = _account_label


class TakeForm(AssignmentForm):
    pass


DRAFT_HELP = (
    "Kept as written and shown in the draft's history. Do not repeat the patient's name or "
    "identifiers here."
)


class NarrativeField(forms.CharField):
    """A narrative typed in a text area. A browser posts each line break as CR LF and counts it as
    one character while typing; the text is read with LF line breaks before its length is checked,
    as the service stores it (signout.diagnosis), so a line break counts once."""

    def to_python(self, value):
        value = super().to_python(value)
        return value.replace("\r\n", "\n").replace("\r", "\n")


class DiagnosisForm(StyledForm, forms.Form):
    """A diagnosis draft: the parts it covers, the diagnosis, the microscopic description and the
    comment. `revision` is the draft's revision the page showed (0 for a new draft). `part_choices`
    are the case's parts as (id, label) the page offers."""

    revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0, max_value=2**31 - 1)
    patient_context = forms.CharField(widget=forms.HiddenInput, min_length=64, max_length=64)
    parts = forms.TypedMultipleChoiceField(
        coerce=int,
        widget=forms.CheckboxSelectMultiple,
        label="Parts",
        help_text="Choose remaining parts that this diagnosis covers. Parts covered by another "
        "diagnosis and rejected parts are unavailable.",
    )
    text = NarrativeField(
        label="Diagnosis",
        max_length=DIAGNOSIS_MAX,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text=f"In the laboratory's own wording. {DRAFT_HELP}",
    )
    microscopic = NarrativeField(
        label="Microscopic description",
        required=False,
        max_length=MICROSCOPIC_MAX,
        widget=forms.Textarea(attrs={"rows": 6}),
        help_text=f"Optional. {DRAFT_HELP}",
    )
    comment = NarrativeField(
        label="Comment",
        required=False,
        max_length=COMMENT_MAX,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=f"Optional. {DRAFT_HELP}",
    )

    def __init__(self, *args, part_choices=(), reviewed=False, **kwargs):
        super().__init__(*args, **kwargs)
        if reviewed:
            self.fields["review"] = forms.CharField(
                widget=forms.HiddenInput, min_length=64, max_length=64, strip=False
            )
        self.fields["parts"].choices = list(part_choices)
        self.fields["parts"].widget.attrs.pop("class", None)
        self.fields["parts"].widget.attrs["class"] = "form-check-input"


class RemoveConfirmForm(StyledForm, forms.Form):
    """The confirmation page of a draft's removal (where the dialog cannot open): it carries the
    revision the page showed, which signout.diagnosis compares under the case lock."""

    # A confirmation for a reviewed draft carries both the revision and the opaque review token.
    revision = forms.CharField(widget=forms.HiddenInput)


# --- Second review ------------------------------------------------------------------------------

REVIEW_HELP = (
    "Only staff who read diagnosis drafts see it; it never reaches a report or the client portal. "
    "Do not repeat the patient's name or identifiers here."
)
KEPT_WITH_REVISIONS = "Kept as written with the draft revisions it was about."


class AskReviewForm(StyledForm, forms.Form):
    """Ask another pathologist for a second review. `seen` is the case's draft history the page
    showed (signout.second_review.draft_mark); `part_choices` are the parts a draft covers, as
    (id, label); `reviewer_choices` the accounts that may be asked (second_review.reviewers)."""

    seen = ClaimField(widget=forms.HiddenInput, min_value=0, max_value=2**63 - 1)
    reviewer = forms.ModelChoiceField(
        queryset=None,
        label="Reviewer",
        empty_label="Choose a pathologist",
        help_text="Another account that holds the Pathologist role. The case stays yours.",
    )
    parts = forms.TypedMultipleChoiceField(
        coerce=int,
        widget=forms.CheckboxSelectMultiple,
        label="Parts",
        help_text="Parts with a diagnosis draft. The reviewer reads the drafts that cover them.",
    )
    question = NarrativeField(
        label="Question",
        max_length=QUESTION_MAX,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text=f"What you want the reviewer to look at. {KEPT_WITH_REVISIONS} {REVIEW_HELP}",
    )

    def __init__(self, *args, part_choices=(), reviewer_queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["reviewer"]
        field.queryset = reviewer_queryset
        field.label_from_instance = _account_label
        self.fields["parts"].choices = list(part_choices)
        self.fields["parts"].widget.attrs["class"] = "form-check-input"


class ReplyReviewForm(StyledForm, forms.Form):
    """The reviewer's reply. `seen` is the case's draft history the page showed."""

    seen = ClaimField(widget=forms.HiddenInput, min_value=0, max_value=2**63 - 1)
    agreement = forms.ChoiceField(
        label="Agreement with the draft",
        choices=ReviewAgreement.choices,
        widget=forms.RadioSelect,
        error_messages={"required": AGREEMENT_REQUIRED, "invalid_choice": AGREEMENT_REQUIRED},
        help_text=(
            "Your laboratory decides what makes a discrepancy minor or major. For several parts, "
            "choose the most serious answer among those you compared. Choose Opinion only when "
            "your reply does not say whether the drafted diagnosis is right, or no draft covers "
            "the parts now."
        ),
    )
    text = NarrativeField(
        label="Reply",
        max_length=REPLY_MAX,
        widget=forms.Textarea(attrs={"rows": 6}),
        help_text=(
            f"Your opinion on the drafts shown. You reply once. {KEPT_WITH_REVISIONS} {REVIEW_HELP}"
        ),
    )


class CloseReviewForm(StyledForm, forms.Form):
    """Resolve or withdraw a request. `seen` is the request's state and the case's draft history
    the page showed ("replied.12")."""

    seen = forms.CharField(widget=forms.HiddenInput, max_length=40, strip=False)
    outcome = forms.ChoiceField(
        label="Outcome",
        choices=ReviewOutcome.choices,
        widget=forms.RadioSelect,
        help_text="Resolved needs the reviewer's reply. Withdraw a request you no longer need.",
    )
    note = NarrativeField(
        label="Note",
        max_length=CLOSING_MAX,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text=(
            "How you resolved the question, or why you withdraw the request. Kept as written. "
            f"{REVIEW_HELP}"
        ),
    )

    def __init__(self, *args, replied=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not replied:
            self.fields["outcome"].choices = [
                (ReviewOutcome.WITHDRAWN, ReviewOutcome.WITHDRAWN.label)
            ]
            self.fields["outcome"].initial = ReviewOutcome.WITHDRAWN
