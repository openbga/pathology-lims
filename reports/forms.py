"""The sign page's form: the claim of what the page showed, the factors the signer types and, in a
laboratory that has remote sites, where the signer reviewed the report.

The form only draws the fields: reports.services.sign_out decides every refusal. Its factor
fields carry the names Confirm it is you uses (accounts.confirmation: PASSWORD_FIELD and
CODE_FIELD), which every request marks as sensitive before any view runs, so an error report never
shows them. Neither is ever drawn with what was typed: the password field draws no value and the
code field none (accounts.confirmation.CodeInput), and a page drawn again after a refusal is built
without them.
"""

from django import forms
from django.forms.utils import ErrorDict

from accounts.confirmation import (
    CODE_FIELD,
    PASSWORD_FIELD,
    CodeInput,
    ConfirmationField,
    PasswordInput,
)
from core.forms import StyledForm
from signout.forms import NarrativeField

from . import remote_sites
from .models import ADDENDUM_RESULTS_MAX, ADDENDUM_TEXT_MAX
from .seen import MAX_LENGTH
from .services import CODE_REQUIRED, PASSWORD_REQUIRED

PASSWORD_HELP = "Signing asks for your password each time. It is not kept."
CODE_HELP = "Your account has an authenticator app, so signing asks for a code from it as well."
REMOTE_SITE_FIELD = "remote_site"
REMOTE_SITE_HELP = (
    "If you reviewed this report away from the laboratory, choose the remote site. The report "
    "prints its code."
)
AT_LABORATORY = "At the laboratory"
# What the signer fills in, by the name the signing services give its errors.
SIGN_FIELDS = {"password": PASSWORD_FIELD, "otp": CODE_FIELD, "remote_site": REMOTE_SITE_FIELD}


def sign_field_error(refusal):
    return hasattr(refusal, "error_dict") and set(refusal.error_dict) <= set(SIGN_FIELDS)


def errors_of(refusal):
    if hasattr(refusal, "message_dict"):
        return refusal.message_dict.items()
    return [(None, refusal.messages)]


class SignForm(StyledForm, forms.Form):
    """`seen`: the claim of what the page showed (reports.selectors.Preview.seen, reports.seen,
    signed by the server). The password field always, the code field when `asks_code` (the
    account has an authenticator app), and the remote site when the laboratory has any."""

    seen = forms.CharField(widget=forms.HiddenInput, required=False, max_length=MAX_LENGTH)

    def __init__(self, *args, asks_code=False, **kwargs):
        super().__init__(*args, **kwargs)
        if sites := remote_sites.offered():
            self.fields[REMOTE_SITE_FIELD] = forms.ChoiceField(
                label="Where you reviewed it",
                required=False,
                choices=[("", AT_LABORATORY), *((str(pk), label) for pk, label in sites)],
                help_text=REMOTE_SITE_HELP,
            )
        self.fields[PASSWORD_FIELD] = ConfirmationField(
            label="Your password",
            strip=False,
            help_text=PASSWORD_HELP,
            widget=PasswordInput(
                attrs={"autocomplete": "current-password", "class": "form-control"}
            ),
            error_messages={"required": PASSWORD_REQUIRED},
        )
        if asks_code:
            self.fields[CODE_FIELD] = ConfirmationField(
                label="Authenticator or recovery code",
                help_text=CODE_HELP,
                widget=CodeInput(
                    attrs={
                        "autocomplete": "one-time-code",
                        "spellcheck": "false",
                        "class": "form-control",
                    }
                ),
                error_messages={"required": CODE_REQUIRED},
            )

    def remote_site_field(self):
        return self[REMOTE_SITE_FIELD] if REMOTE_SITE_FIELD in self.fields else None

    def keep_remote_site(self, value):
        """Before a refused signature is drawn again: say so when the site chosen (`value`, which
        this form carries) is no longer offered, so it never turns into At the laboratory unseen."""
        field = self.fields.get(REMOTE_SITE_FIELD)
        if value and (field is None or not field.valid_value(value)):
            name = REMOTE_SITE_FIELD if field is not None else None
            if remote_sites.NOT_OFFERED not in self.errors.get(name or "__all__", ()):
                self.add_error(name, remote_sites.NOT_OFFERED)

    def password_field(self):
        return self[PASSWORD_FIELD]

    def code_field(self):
        return self[CODE_FIELD] if CODE_FIELD in self.fields else None

    @classmethod
    def review(cls, preview, *, refusal=None, **initial):
        """Draw a new confirmation from the checked review. Never bind the posted factors. It
        keeps the remote site chosen before (`remote_site`)."""
        form = cls(initial={"seen": preview.seen, **initial}, asks_code=preview.asks_code)
        if refusal is not None or initial.get(REMOTE_SITE_FIELD):
            form._errors = ErrorDict()
            form.cleaned_data = {}
            for name, errors in errors_of(refusal) if refusal is not None else ():
                field = SIGN_FIELDS.get(name)
                for error in errors:
                    form.add_error(field if field in form.fields else None, error)
            form.keep_remote_site(initial.get(REMOTE_SITE_FIELD))
        return form


ADDENDUM_HELP = "Leave out patient names, identifiers and other identifying details."
REFERRAL_HELP = f"{ADDENDUM_HELP} Leave out the original report number."


class AddendumDraftForm(StyledForm, forms.Form):
    """Narrative for an explicit review, and the remote site chosen at an earlier one, for the next
    to show again. The page keeps no typing across sign-ins."""

    step = forms.CharField(widget=forms.HiddenInput, initial="preview")
    remote_site = forms.CharField(widget=forms.HiddenInput, required=False)
    text = NarrativeField(
        label="Addendum text",
        max_length=ADDENDUM_TEXT_MAX,
        widget=forms.Textarea(attrs={"rows": 5, "autocomplete": "off"}),
        help_text=ADDENDUM_HELP,
    )
    results = NarrativeField(
        label="Further-work results",
        required=False,
        max_length=ADDENDUM_RESULTS_MAX,
        widget=forms.Textarea(attrs={"rows": 4, "autocomplete": "off"}),
        help_text=ADDENDUM_HELP,
    )

    def __init__(self, *args, completion=None, referral=None, **kwargs):
        super().__init__(*args, **kwargs)
        if referral is not None:
            self.fields["text"].label = "Send-out summary"
            self.fields["text"].help_text = "Enter the local laboratory's summary. " + REFERRAL_HELP
            del self.fields["results"]
            self.fields["referral_source"] = forms.CharField(
                widget=forms.HiddenInput, initial=referral.pk
            )
        if completion is not None:
            limit = ADDENDUM_RESULTS_MAX - len(completion.prefix)
            results = self.fields["results"]
            self.fields["results"] = NarrativeField(
                label=results.label,
                max_length=limit,
                widget=results.widget,
                help_text=(
                    f"Enter up to {limit:,} characters. The order and output identifiers are "
                    f"added automatically. {ADDENDUM_HELP}"
                ),
            )


class AddendumReviewForm(SignForm):
    """The reviewed text and evidence, plus the signer's fresh confirmation."""

    step = forms.CharField(widget=forms.HiddenInput, initial="confirm")
    text = forms.CharField(widget=forms.HiddenInput)
    results = forms.CharField(widget=forms.HiddenInput, required=False)
    referral_source = forms.CharField(widget=forms.HiddenInput, required=False)
