"""Enter replacements for exact fields. A blank entry leaves the source field alone."""

from django import forms
from django.views.decorators.debug import sensitive_variables

from core.forms import StyledForm
from signout.forms import NarrativeField

from .amendment_fields import BAD_SELECTION, IDENTITY_KEYS
from .amendments import CATEGORY_CHANGED
from .forms import ADDENDUM_HELP, SignForm, errors_of
from .marker_fields import CHOICE_CHANGED
from .models import AMENDMENT_REASON_MAX

CORRECT_PRINTED_CALL_LOG = "Correct printed call log"


def selected_category(pk, revision):
    return f"{pk}:{revision}"


def identity_entries(post):
    return any(key in post or f"clear_{key}" in post for key in IDENTITY_KEYS)


def replacement_label(field, value):
    """A saved or stale proposal names the exact list revision, never its database key."""
    if field.marker_attribute == "choice" and value:
        return dict(field.choices).get(value, "Selection no longer available")
    return value


def _entry(field):
    """Offer only replacement values. The service validates against the frozen report."""
    options = {"class": "form-control", "autocomplete": "off"}
    help_text = ""
    key = field.key
    if field.marker_attribute == "choice":
        return forms.ChoiceField(
            label=field.label,
            required=False,
            choices=[("", "Leave unchanged"), *field.choices],
            widget=forms.Select(attrs={"class": "form-select", "autocomplete": "off"}),
            error_messages={"invalid_choice": CHOICE_CHANGED},
            help_text="" if field.choices else "No active results are available to select.",
        )
    if field.marker_attribute in ("intensity", "proportion"):
        widget = forms.TextInput(attrs={**options, "spellcheck": "false"})
        help_text = (
            "Use up to 12 digits before the decimal point and 6 after it. A sign is optional."
        )
    elif field.marker_attribute == "narrative":
        widget = forms.Textarea(attrs={**options, "rows": 3, "spellcheck": "false"})
        help_text = ADDENDUM_HELP
    elif key == "collected_on":
        widget = forms.DateInput(attrs={**options, "type": "date"}, format="%Y-%m-%d")
        help_text = (
            "Use YYYY-MM-DD. The age at collection stays as signed. "
            "Check that it still applies before saving a different date."
        )
    elif key == "collected_time":
        widget = forms.TextInput(attrs={**options, "placeholder": "HH:MM"})
        help_text = "Use the laboratory's local time in 24-hour HH:MM format."
    elif key.startswith(("diagnosis:", "comment:")) or key == "clinical_history":
        widget = forms.Textarea(attrs={**options, "rows": 3})
        help_text = ADDENDUM_HELP
    else:
        widget = forms.TextInput(attrs={**options, "spellcheck": "false"})
        if not field.identity:
            help_text = ADDENDUM_HELP
    return NarrativeField(
        label=field.label,
        required=False,
        widget=widget,
        max_length=field.limit,
        help_text=help_text,
    )


def _section(field):
    if field.marker_attribute:
        return "Marker results"
    if field.identity:
        return "Patient identification"
    if field.key.startswith(("diagnosis:", "comment:")):
        return "Diagnoses and comments"
    if field.key.startswith("site:"):
        return "Part sites"
    return "Accession details"


class AmendmentForm(StyledForm, forms.Form):
    """Open a draft with its explanation or save the author's entire proposed correction."""

    category = forms.ChoiceField(
        label="Category",
        help_text="Choose the laboratory's category for this correction. Clients see its wording.",
        error_messages={"invalid_choice": CATEGORY_CHANGED},
    )
    reason = NarrativeField(
        label="Reason",
        max_length=AMENDMENT_REASON_MAX,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text=f"Explain the correction for the amended report. {ADDENDUM_HELP}",
    )

    @sensitive_variables()
    def __init__(self, data=None, *, categories, editor=None):
        super().__init__(data)
        self.fields["category"].choices = [("", "Choose a category"), *categories]
        self.editor = editor
        self.sections = {}
        if editor is None:
            return
        self.fields["correct_call_log"] = forms.BooleanField(
            label=CORRECT_PRINTED_CALL_LOG,
            widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
            initial=editor.correct_call_log,
            required=False,
            help_text="Select this if the printed conversations need to change.",
        )
        self.initial["reason"] = editor.reason
        if not editor.category_changed:
            self.initial["category"] = selected_category(
                editor.category_id, editor.category_revision
            )
        for name, value in (
            ("draft", editor.draft_id),
            ("revision", editor.revision),
            ("source", editor.source_id),
        ):
            self.fields[name] = forms.IntegerField(widget=forms.HiddenInput, initial=value)
        if editor.source_changed:
            self.fields["reapply"] = forms.BooleanField(
                label=f"I checked {editor.source_number} and want to apply these changes to it.",
                widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
                error_messages={"required": "Check the new source report before saving."},
            )
        for field in editor.fields:
            key = field.key
            self.fields[key] = _entry(field)
            self.initial[key] = editor.values.get(key, "")
            clear = None
            if not field.required:
                clear_key = f"clear_{key}"
                self.fields[clear_key] = forms.BooleanField(
                    label=f"Clear {field.label[0].lower()}{field.label[1:]}",
                    widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
                    initial=editor.values.get(key) == "",
                    required=False,
                )
                clear = self[clear_key]
            self.sections.setdefault(_section(field), []).append((self[key], clear))

    @sensitive_variables()
    def clean(self):
        data = super().clean()
        if self.data.keys() - self.fields.keys() - {"csrfmiddlewaretoken", "step"}:
            self.add_error(None, BAD_SELECTION)
        if self.editor is None:
            return data
        changes = []
        for field in self.editor.fields:
            key = field.key
            value = data.get(key)
            if data.get(f"clear_{key}"):
                if value:
                    self.add_error(key, "Enter a replacement or select Clear. Choose only one.")
                changes.append((key, ""))
            elif value:
                changes.append((key, value))
        data["values"] = changes
        return data

    def selection(self):
        # ChoiceField has checked the whole pair against the current, active choices.
        category_id, revision = self.cleaned_data["category"].split(":")
        return {
            "category_id": int(category_id),
            "category_revision": int(revision),
            "reason": self.cleaned_data["reason"],
        }

    def matches_save(self):
        """Review never saves or discards an edit made since the last save."""
        return (
            not self.editor.source_changed
            and not self.editor.category_changed
            and self.cleaned_data["category"] == self.initial["category"]
            and self.cleaned_data["reason"] == self.editor.reason
            and dict(self.cleaned_data["values"]) == self.editor.values
            and self.cleaned_data["correct_call_log"] == self.editor.correct_call_log
        )

    def refused(self, refusal):
        for name, errors in errors_of(refusal):
            for error in errors:
                if error not in self.errors.get(name or "__all__", ()):
                    self.add_error(name if name in self.fields else None, error)


class AmendmentReviewForm(SignForm):
    """Only the revision and its keyed review travel back with the fresh factors."""

    revision = forms.IntegerField(widget=forms.HiddenInput)
