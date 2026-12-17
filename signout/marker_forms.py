"""Result entry without numeric coercion or saved typing."""

from django import forms
from django.utils.crypto import salted_hmac

from core.forms import StyledForm

from .forms import NarrativeField
from .marker_values import NARRATIVE_MAX, QUANTITY_MAX, REASON_MAX, UNIT_MAX

PRIVATE_TEXT = {"autocomplete": "off", "spellcheck": "false"}


def editor_intent(token, *, withdrawing):
    """Bind the reviewed result token to the action offered on this page."""
    action = "withdraw" if withdrawing else "save"
    return salted_hmac("signout.marker.intent", f"{action}:{token}", algorithm="sha256").hexdigest()


class MarkerWithdrawalForm(StyledForm, forms.Form):
    withdrawing = True
    token = forms.CharField(max_length=64, widget=forms.HiddenInput)
    intent = forms.CharField(max_length=64, widget=forms.HiddenInput)
    reason = NarrativeField(
        max_length=REASON_MAX,
        help_text="Leave patient names and identifiers out of the reason.",
        widget=forms.Textarea(attrs={**PRIVATE_TEXT, "rows": 3}),
    )

    def __init__(self, *args, editor, **kwargs):
        super().__init__(
            *args,
            initial={
                "token": editor.token,
                "intent": editor_intent(editor.token, withdrawing=self.withdrawing),
            },
            **kwargs,
        )


class MarkerResultForm(MarkerWithdrawalForm):
    withdrawing = False
    choice_revision_id = forms.TypedChoiceField(
        label="Result from list",
        required=False,
        coerce=int,
        empty_value=None,
        widget=forms.Select(attrs={"autocomplete": "off"}),
        error_messages={"invalid_choice": "Choose a result from the list."},
    )
    narrative = NarrativeField(
        label="Result text",
        required=False,
        max_length=NARRATIVE_MAX,
        help_text="Leave patient names and identifiers out of the result.",
        widget=forms.Textarea(attrs={**PRIVATE_TEXT, "rows": 4}),
    )
    intensity = forms.CharField(
        max_length=QUANTITY_MAX, required=False, widget=forms.TextInput(attrs=PRIVATE_TEXT)
    )
    intensity_unit = forms.CharField(
        max_length=UNIT_MAX, required=False, widget=forms.TextInput(attrs=PRIVATE_TEXT)
    )
    proportion = forms.CharField(
        max_length=QUANTITY_MAX, required=False, widget=forms.TextInput(attrs=PRIVATE_TEXT)
    )
    proportion_unit = forms.CharField(
        max_length=UNIT_MAX, required=False, widget=forms.TextInput(attrs=PRIVATE_TEXT)
    )
    field_order = (
        "choice_revision_id",
        "narrative",
        "intensity",
        "intensity_unit",
        "proportion",
        "proportion_unit",
        "reason",
        "token",
        "intent",
    )

    def __init__(self, *args, editor, **kwargs):
        super().__init__(*args, editor=editor, **kwargs)
        self.fields["choice_revision_id"].choices = [("", "No selection")] + [
            (choice.pk, f"{choice.name} ({choice.code}, revision {choice.sequence})")
            for choice in editor.choices
        ]
        if not editor.row.history:
            del self.fields["reason"]
        if editor.row.current:
            self.initial.update(
                (name, getattr(editor.row.current, name))
                for name in self.fields
                if name not in {"token", "intent", "reason"}
            )
