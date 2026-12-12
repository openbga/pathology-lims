"""Configuration forms for reusable text."""

from django import forms

from catalog.models import Procedure
from core.forms import SearchFilter, StyledForm

from .models import CODE_HELP, CODE_MAX, REASON_HELP, REASON_MAX, TEXT_HELP, TEXT_MAX, Scope, Target
from .services import normalise_code

ANY_PROCEDURE = "any"


def _procedure_choices():
    active = Procedure.objects.filter(is_active=True).values_list("pk", "name")
    return [("", "Choose a procedure"), (ANY_PROCEDURE, "Any procedure"), *active]


class SnippetFilter(SearchFilter):
    target = forms.ChoiceField(
        label="Narrative field", required=False, choices=[("", "All fields"), *Target.choices]
    )
    status = forms.ChoiceField(
        required=False, choices=[("", "All statuses"), ("active", "Active"), ("retired", "Retired")]
    )


class MultilineField(forms.CharField):
    def to_python(self, value):
        return super().to_python(value).replace("\r\n", "\n").replace("\r", "\n")


class NewSnippetForm(StyledForm, forms.Form):
    scope = forms.ChoiceField(
        help_text="Personal is for your own use. Shared is available to staff "
        "working in that field.",
        error_messages={
            "required": "Choose a scope.",
            "invalid_choice": "That scope is unavailable. Review the wording and choose a scope.",
        },
    )
    target = forms.ChoiceField(
        label="Narrative field",
        choices=[("", "Choose a narrative field"), *Target.choices],
        error_messages={"invalid_choice": "Choose an available narrative field."},
    )
    code = forms.CharField(
        max_length=CODE_MAX,
        help_text=CODE_HELP,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )
    procedure = forms.ChoiceField(
        required=False,
        choices=_procedure_choices,
        help_text="For shared gross text, select a procedure or choose Any procedure.",
        error_messages={
            "invalid_choice": "That procedure is unavailable. Choose an active procedure "
            "or Any procedure.",
        },
    )
    text = MultilineField(
        label="Snippet text",
        max_length=TEXT_MAX,
        help_text=TEXT_HELP,
        widget=forms.Textarea(attrs={"rows": 5, "autocomplete": "off"}),
    )

    def __init__(self, *args, scopes, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["scope"].choices = [
            ("", "Choose a scope"),
            *((scope, scope.label) for scope in scopes),
        ]
        if Scope.SHARED not in scopes:
            del self.fields["procedure"]

    def clean_code(self):
        try:
            return normalise_code(self.cleaned_data["code"])
        except forms.ValidationError:
            raise forms.ValidationError(CODE_HELP) from None

    def clean(self):
        data = super().clean()
        scope, target, procedure = data.get("scope"), data.get("target"), data.get("procedure")
        if "procedure" not in self.fields and self.data.get("procedure"):
            self.add_error(None, "Choose a procedure only for shared gross text.")
        elif scope == Scope.SHARED and target == Target.GROSS:
            if procedure == "":
                self.add_error("procedure", "Choose a procedure or select Any procedure.")
        elif scope and target and procedure:
            self.add_error("procedure", "Choose a procedure only for shared gross text.")
        return data

    def details(self):
        details = self.cleaned_data.copy()
        procedure = details.pop("procedure", "")
        details["procedure_id"] = int(procedure) if procedure not in ("", ANY_PROCEDURE) else None
        return details


class RetireSnippetForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(
        widget=forms.HiddenInput, min_value=1, max_value=2**31 - 1
    )
    reason = MultilineField(
        label="Reason for retirement",
        max_length=REASON_MAX,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
    )


class EditSnippetForm(RetireSnippetForm):
    text = NewSnippetForm.base_fields["text"]
    reason = MultilineField(
        label="Reason for change",
        max_length=REASON_MAX,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
    )
    field_order = ("text", "reason", "expected_revision")
