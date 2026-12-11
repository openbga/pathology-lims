"""Forms of emergency access: start a use (with Confirm it is you), review one, the laboratory's
settings (with Confirm it is you), and the list's filter."""

from django import forms

from accounts.confirmation import ConfirmIdentity
from accounts.roles import ROLE_LABELS, ROLES
from core.forms import SearchFilter
from core.lab_profile_forms import GroupedForm

from .models import MAX_MINUTES, MAX_REASONS, MIN_MINUTES, REASON_MAX, EmergencyOutcome
from .selectors import STATUS_CHOICES, USED_BY_CHOICES
from .services import (
    EXPLANATION_LIMIT,
    EXPLANATION_REQUIRED,
    MINUTES_RANGE,
    NOTE_LIMIT,
    NOTE_REQUIRED,
    OUTCOME_REQUIRED,
    REASON_REQUIRED,
)

EXPLANATION_HELP = (
    "Say who needs the information and why it cannot wait, for example who called and what they "
    "asked. Leave out patient information: no names, identifiers or dates of birth. Reviewers "
    "read it, and it is kept as written."
)


class StartForm(ConfirmIdentity, GroupedForm, forms.Form):
    """Start emergency access on one case (emergency.services.start): a reason from the
    laboratory's list (`reasons`, as the page's reading of the settings holds them), the reason in
    the person's own words, and Confirm it is you. `settings_revision` is the settings' revision
    the page showed: the start is refused when they changed since."""

    reason = forms.ChoiceField(
        label="Why you need it",
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
        error_messages={"required": REASON_REQUIRED, "invalid_choice": REASON_REQUIRED},
    )
    explanation = forms.CharField(
        label="In your own words",
        max_length=EXPLANATION_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3, "class": "form-control"}),
        help_text=EXPLANATION_HELP,
        error_messages={"required": EXPLANATION_REQUIRED},
    )
    settings_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    groups = (("Your reason", ["reason", "explanation"]),)

    def __init__(self, *args, reasons=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reason"].choices = [(reason, reason) for reason in reasons]

    def confirmation_help(self):
        from accounts.confirmation import window_label

        password, code = self.confirm_with or (False, False)
        asked = (
            "your password and a code from your authenticator app (or a recovery code)"
            if password and code
            else "a code from your authenticator app (or a recovery code)"
            if code
            else "your password"
        )
        return (
            f"Starting emergency access asks for {asked}, so the record names the person who "
            f"used it. Once you have confirmed, you are not asked again in this browser for "
            f"{window_label()}."
        )


class ReviewForm(GroupedForm, forms.Form):
    """Record the review of an ended use (emergency.services.record_review). `shown` is the
    evidence the service issued the reviewer with the page (services.review_evidence), drawn
    afresh each time the form is drawn, sent back with it."""

    outcome = forms.ChoiceField(
        label="Outcome",
        choices=EmergencyOutcome.choices,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
        error_messages={"required": OUTCOME_REQUIRED, "invalid_choice": OUTCOME_REQUIRED},
    )
    note = forms.CharField(
        label="What you checked and found",
        max_length=NOTE_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3, "class": "form-control"}),
        help_text=(
            "For example whom you asked and whether the reason held. Leave out patient "
            "information. Kept with the review as written; it cannot be changed afterwards."
        ),
        error_messages={"required": NOTE_REQUIRED},
    )
    # What the page showed this reviewer, as the service issued it signed (services.
    # review_evidence): passed back as it came. The review is refused when it does not verify or
    # what it states changed meanwhile.
    shown = forms.CharField(widget=forms.HiddenInput, required=False, strip=False)
    groups = (("Your review", ["outcome", "note"]),)


ROLE_CHOICES = [(role, ROLE_LABELS[role]) for role in ROLES]


class ReasonsField(forms.CharField):
    """The laboratory's reasons, one a line; the service checks them."""

    widget = forms.Textarea

    def to_python(self, value):
        text = super().to_python(value) or ""
        return [line.strip() for line in text.splitlines() if line.strip()]

    def prepare_value(self, value):
        if isinstance(value, list | tuple):
            return "\n".join(value)
        return value


class SettingsForm(ConfirmIdentity, GroupedForm, forms.Form):
    """Set the laboratory's emergency access settings (emergency.services.save_settings), with a
    reason. `expected_revision` is the revision the form showed. Saving asks the person to
    confirm it is them (accounts.confirmation)."""

    minutes = forms.IntegerField(
        label="Time limit",
        required=False,
        min_value=MIN_MINUTES,
        max_value=MAX_MINUTES,
        help_text=(
            f"Minutes, from {MIN_MINUTES} to {MAX_MINUTES}, from when a person starts emergency "
            "access. Leave it empty and emergency access cannot be started."
        ),
        error_messages={"min_value": MINUTES_RANGE, "max_value": MINUTES_RANGE},
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "class": "form-control"}),
    )
    notify_roles = forms.MultipleChoiceField(
        label="Tell the staff with these roles",
        choices=ROLE_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text=(
            "Where the deployment sends email, each active staff account with one of these roles "
            "and an email address gets a notice naming the case number only, whenever someone "
            "starts emergency access (not the person who started it). Only the roles chosen: "
            "choosing Laboratory supervisor does not tell the Administrator role."
        ),
    )
    reasons = ReasonsField(
        label="Reasons to choose from",
        required=False,
        widget=forms.Textarea(attrs={"rows": 4, "class": "form-control"}),
        help_text=(
            f"One a line, at most {MAX_REASONS}, each up to {REASON_MAX} characters, for example "
            "Reporting a critical or urgent finding. The person also explains in their own words. "
            "Staff choose from this list and it is kept in the history: write no patient "
            "information here."
        ),
    )
    reason = forms.CharField(
        label="Reason for this change",
        max_length=2000,
        help_text=(
            "Kept with the change in the history on Security settings, as written. Leave out "
            "patient information: no names, identifiers or dates of birth."
        ),
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    groups = (
        ("Emergency access", ["minutes", "notify_roles", "reasons"]),
        ("Why", ["reason"]),
    )


class UseFilter(SearchFilter):
    """The list's filter: the status, who used it (Someone else leaves out the reader's own uses),
    and a case number or a person's username in the search."""

    status = forms.ChoiceField(required=False, label="Status", choices=STATUS_CHOICES)
    used_by = forms.ChoiceField(required=False, label="Used by", choices=USED_BY_CHOICES)
