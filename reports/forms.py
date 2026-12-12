"""The sign page's form: the claim of what the page showed, and the factors the signer types.

The form only draws the fields: reports.services.sign_out decides every refusal. Its factor
fields carry the names Confirm it is you uses (accounts.confirmation: PASSWORD_FIELD and
CODE_FIELD), which every request marks as sensitive before any view runs, so an error report never
shows them. Neither is ever drawn with what was typed: the password field draws no value and the
code field none (accounts.confirmation.CodeInput), and a page drawn again after a refusal is built
without them.
"""

from django import forms

from accounts.confirmation import (
    CODE_FIELD,
    PASSWORD_FIELD,
    CodeInput,
    ConfirmationField,
    PasswordInput,
)
from core.forms import StyledForm

from .seen import MAX_LENGTH
from .services import CODE_REQUIRED, PASSWORD_REQUIRED

PASSWORD_HELP = "Signing asks for your password each time. It is not kept."
CODE_HELP = "Your account has an authenticator app, so signing asks for a code from it as well."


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
