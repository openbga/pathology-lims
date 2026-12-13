"""The sign page's form: the claim of what the page showed, and the factors the signer types.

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

from .models import ADDENDUM_RESULTS_MAX, ADDENDUM_TEXT_MAX
from .seen import MAX_LENGTH
from .services import CODE_REQUIRED, PASSWORD_REQUIRED

PASSWORD_HELP = "Signing asks for your password each time. It is not kept."
CODE_HELP = "Your account has an authenticator app, so signing asks for a code from it as well."
FACTOR_FIELDS = {"password": PASSWORD_FIELD, "otp": CODE_FIELD}


def factor_error(refusal):
    return hasattr(refusal, "error_dict") and set(refusal.error_dict) <= set(FACTOR_FIELDS)


def errors_of(refusal):
    if hasattr(refusal, "message_dict"):
        return refusal.message_dict.items()
    return [(None, refusal.messages)]


class SignForm(StyledForm, forms.Form):
    """`seen`: the claim of what the page showed (reports.selectors.Preview.seen, reports.seen,
    signed by the server). The password field always, and the code field when `asks_code` (the
    account has an authenticator app)."""

    seen = forms.CharField(widget=forms.HiddenInput, required=False, max_length=MAX_LENGTH)

    def __init__(self, *args, asks_code=False, **kwargs):
        super().__init__(*args, **kwargs)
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

    def password_field(self):
        return self[PASSWORD_FIELD]

    def code_field(self):
        return self[CODE_FIELD] if CODE_FIELD in self.fields else None

    @classmethod
    def review(cls, preview, *, refusal=None, **initial):
        """Draw a new confirmation from the checked review. Never bind the posted factors."""
        form = cls(initial={"seen": preview.seen, **initial}, asks_code=preview.asks_code)
        if refusal is not None:
            form._errors = ErrorDict()
            form.cleaned_data = {}
            for name, errors in errors_of(refusal):
                field = FACTOR_FIELDS.get(name)
                for error in errors:
                    form.add_error(field if field in form.fields else None, error)
        return form


ADDENDUM_HELP = "Leave out patient names, identifiers and other identifying details."
REFERRAL_HELP = f"{ADDENDUM_HELP} Leave out the original report number."


class AddendumDraftForm(StyledForm, forms.Form):
    """Narrative for an explicit review. The page keeps no typing across sign-ins."""

    step = forms.CharField(widget=forms.HiddenInput, initial="preview")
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
