"""Enter replacements for exact fields. A blank entry leaves the source field alone."""

from itertools import batched

from django import forms
from django.views.decorators.debug import sensitive_variables

from core.forms import StyledForm
from signout.forms import NarrativeField

from .amendment_fields import BAD_SELECTION, FINDING_CHANGED, IDENTITY_KEYS
from .amendments import CATEGORY_CHANGED
from .clinical_fields import PREFIX, RESULT_CHANGED
from .forms import ADDENDUM_HELP, REFERRAL_HELP, SignForm, errors_of
from .intraoperative_fields import STALE_CALL
from .marker_fields import ATTRIBUTES, CHOICE_CHANGED
from .models import AMENDMENT_REASON_MAX
from .referrals import CHANGED as REFERRAL_CHANGED
from .referrals import SUMMARY

CORRECT_PRINTED_CALL_LOG = "Correct printed call log"
OUTPUTS_PER_GROUP = 10
SELECT_ORIGINAL = "I reviewed this original and want to use it for the correction."


class _OriginalCheckbox(forms.CheckboxInput):
    """An unchecked box submits nothing. A checked box submits the exact review token."""

    def __init__(self, token):
        super().__init__(
            attrs={"class": "form-check-input", "value": token, "autocomplete": "off"},
            check_test=lambda value: value == token,
        )

    def format_value(self, value):
        return None  # Always render the current token, including after a stale submission.

    def value_from_datadict(self, data, files, name):
        return data.get(name, "")


def selected_category(pk, revision):
    return f"{pk}:{revision}"


def identity_entries(post):
    return any(key in post or f"clear_{key}" in post for key in IDENTITY_KEYS)


def _choice(field):
    return (
        field.finding
        or field.result
        or field.marker_attribute == "choice"
        or (field.intraoperative and not field.key.endswith(":preliminary"))
    )


def replacement_label(field, value):
    """A saved or stale proposal names the exact list revision, never its database key."""
    if _choice(field) and value:
        return dict(field.choices).get(value, "Selection no longer available")
    return value


def _replacement_choice(field, unavailable):
    choices = [("", "Leave unchanged")]
    if unavailable:
        choices = [("", "Choose again"), ("keep", "Leave unchanged")]
    required = "Choose a current result or select Leave unchanged."
    invalid = FINDING_CHANGED if field.finding else CHOICE_CHANGED
    help_text = "" if field.choices else "No active results are available to select."
    if field.result:
        required = invalid = RESULT_CHANGED
        help_text = "" if field.choices else "No reviewed correction is available to select."
    if field.intraoperative:
        required = "Choose an available replacement or select Leave unchanged."
        if field.key.endswith(":call"):
            invalid = STALE_CALL
            if not field.choices:
                help_text = "No replacement communications are available. Check the case Call log."
        else:
            invalid = "Choose an available replacement."
    return forms.ChoiceField(
        label=field.label,
        required=unavailable,
        choices=[*choices, *field.choices],
        widget=forms.Select(attrs={"class": "form-select", "autocomplete": "off"}),
        error_messages={"invalid_choice": invalid, "required": required},
        help_text=help_text,
    )


def _entry(field, *, unavailable=False):
    """Offer only replacement values. The service validates against the frozen report."""
    options = {"class": "form-control", "autocomplete": "off"}
    help_text = ""
    key = field.key
    if _choice(field):
        return _replacement_choice(field, unavailable)
    if field.marker_attribute in ("intensity", "proportion"):
        widget = forms.TextInput(attrs={**options, "spellcheck": "false"})
        help_text = (
            "Use up to 12 digits before the decimal point and 6 after it. A sign is optional."
        )
    elif (
        field.intraoperative or field.marker_attribute == "narrative" or key.startswith("adequacy:")
    ):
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
    elif key.startswith(("diagnosis:", "comment:")) or key in ("clinical_history", SUMMARY):
        widget = forms.Textarea(attrs={**options, "rows": 3})
        help_text = REFERRAL_HELP if key == SUMMARY else ADDENDUM_HELP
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
    if field.finding:
        return "Gynecologic findings"
    if field.result:
        return "Clinical results"
    if field.key == SUMMARY:
        return "Send-out summary"
    if field.marker_attribute:
        return "Marker results"
    if field.identity:
        return "Patient identification"
    if field.key.startswith(("diagnosis:", "comment:")):
        return "Diagnoses and comments"
    if field.key.startswith("site:"):
        return "Part sites"
    if field.key.startswith("adequacy:"):
        return "Cytology adequacy"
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
    def __init__(self, data=None, *, categories, editor=None, group="1"):
        super().__init__(data)
        self.fields["category"].choices = [("", "Choose a category"), *categories]
        self.editor = editor
        self.sections = {}
        self.consultations = {}
        self.marker_group = None
        self._saved_groups = {}
        self.conflicts = {}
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
        switching = self.data.get("step") == "outputs"
        if not editor.category_changed:
            self.initial["category"] = selected_category(
                editor.category_id, editor.category_revision
            )
        elif switching:
            self.fields["category"].required = False
        for name, value in (
            ("draft", editor.draft_id),
            ("revision", editor.revision),
            ("source", editor.source_id),
        ):
            self.fields[name] = forms.IntegerField(widget=forms.HiddenInput, initial=value)
        if editor.source_changed:
            self.fields["reapply"] = forms.BooleanField(
                label=f"I checked {editor.source_number} and want to apply these changes to it.",
                required=not switching,
                widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
                error_messages={"required": "Check the new source report before saving."},
            )
        original = getattr(editor, "referral", None)
        if original:
            self.initial["referral_token"] = original.token if editor.referral_selected else ""
            self.fields["referral_token"] = forms.ChoiceField(
                label=SELECT_ORIGINAL,
                choices=[(original.token, SELECT_ORIGINAL)],
                widget=_OriginalCheckbox(original.token),
                required=False,
                error_messages={"invalid_choice": REFERRAL_CHANGED},
            )
        for field in self._visible_fields(group):
            key = field.key
            unavailable = field.unavailable(editor.values)
            self.fields[key] = _entry(field, unavailable=unavailable)
            if key == SUMMARY and not original:
                self.fields[key].disabled = True
            if editor.source_changed and field.marker_conflict:
                self.fields[key].help_text = (
                    "Check this saved edit against the new source. " + self.fields[key].help_text
                )
            self.initial[key] = "" if unavailable else editor.values.get(key, "")
            if field.intraoperative:
                _, number, _ = key.split(":")
                self.consultations.setdefault(number, []).append(self[key])
                continue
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
    def _visible_fields(self, group):
        """Keep an output's six fields together. Only the visible group posts controls."""
        markers = (field for field in self.editor.fields if field.marker_attribute)
        groups = list(batched(markers, OUTPUTS_PER_GROUP * len(ATTRIBUTES), strict=False))
        if len(groups) <= 1:
            return self.editor.fields
        choices = {}
        for number, fields in enumerate(groups, 1):
            first, last = (field.key.split(":")[1] for field in (fields[0], fields[-1]))
            label = first if first == last else f"{first} to {last}"
            if any(field.key in self.editor.values for field in fields):
                label += (
                    " (needs review)"
                    if any(field.marker_conflict for field in fields)
                    else " (saved changes)"
                )
                self._saved_groups.update({field.key: (number, field.label) for field in fields})
            choices[str(number)] = f"{number}. {label}"
        self.marker_group = group if group in choices else "1"
        self.fields["current_group"] = forms.IntegerField(
            widget=forms.HiddenInput, initial=int(self.marker_group)
        )
        self.fields["output_group"] = forms.ChoiceField(
            label="Output group",
            choices=choices,
            initial=self.marker_group,
            widget=forms.Select(attrs={"autocomplete": "off"}),
            error_messages={"invalid_choice": "Choose one of the listed output groups."},
        )
        self.group_count = len(groups)
        visible = groups[int(self.marker_group) - 1]
        if self.editor.source_changed:
            for field in self.editor.fields:
                if field.marker_conflict and field not in visible:
                    number, label = self._saved_groups[field.key]
                    self.conflicts[field.key] = (
                        f"Group {number} · {label}",
                        replacement_label(field, self.editor.values[field.key]),
                    )
            if self.conflicts:
                self.fields["leave_conflicts"] = forms.BooleanField(
                    label="Leave the listed changes in the previous draft revision",
                    required=False,
                    widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
                    help_text=(
                        "Saving will omit only these conflicting edits from other groups. "
                        "Reenter any you still need after saving."
                    ),
                )
        regular = tuple(field for field in self.editor.fields if not field.marker_attribute)
        return regular + visible

    @sensitive_variables()
    def clean(self):
        data = super().clean()
        unknown = self.data.keys() - self.fields.keys() - {"csrfmiddlewaretoken", "step"}
        # A result corrected again while the page was open is no longer offered.
        gone = {key for key in unknown if key.startswith(PREFIX)}
        if unknown - gone:
            self.add_error(None, BAD_SELECTION)
        elif any(self.data.get(key) for key in gone):
            self.add_error(None, RESULT_CHANGED)
        if self.editor is None:
            return data
        if data.get("leave_conflicts") and self.data.get("step") != "save":
            self.add_error("leave_conflicts", "Use this option only when saving changes.")
        if self.data.get("step") == "outputs":
            if not self.marker_group:
                self.add_error(None, BAD_SELECTION)
            elif any(key.startswith(("marker:", "clear_marker:")) for key in self.changed_data):
                self.add_error("output_group", "Save your marker changes before switching groups.")
        changes = []
        for field in self.editor.fields:
            key = field.key
            if field.marker_attribute and key not in self.fields:
                # Restore only this revision's saved proposals, including an explicit Clear.
                if data.get("reapply") and data.get("leave_conflicts") and key in self.conflicts:
                    continue
                if key in self.editor.values:
                    changes.append((key, self.editor.values[key]))
                continue
            if self.marker_group and field.marker_attribute and key not in self.data:
                self.add_error(key, BAD_SELECTION)
                continue
            value = data.get(key)
            if value == "keep" and field.unavailable(self.editor.values):
                continue
            if data.get(f"clear_{key}"):
                if value:
                    self.add_error(key, "Enter a replacement or select Clear. Choose only one.")
                changes.append((key, ""))
            elif value:
                changes.append((key, value))
        data["values"] = changes
        original = getattr(self.editor, "referral", None)
        if original and self.data.get("step") in {"save", "preview"}:
            if data.get("referral_token") and not data.get(SUMMARY) and SUMMARY not in self.errors:
                self.add_error(SUMMARY, "Enter the local summary for this original.")
            elif (
                "referral_token" not in self.errors
                and not data.get("referral_token")
                and (
                    data.get(SUMMARY)
                    or self.editor.referral_required
                    or self.editor.referral_changed
                )
            ):
                self.add_error("referral_token", "Review and select the shown original.")
        return data

    @sensitive_variables()
    def switch_outputs(self, categories):
        """Only marker controls change. Keep edits to fields still on the page."""
        form = AmendmentForm(
            categories=categories, editor=self.editor, group=self.cleaned_data["output_group"]
        )
        form.switched_outputs = True
        for name in self.changed_data:
            if name != "output_group":
                form.initial[name] = self.cleaned_data[name]
        return form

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
            and self.cleaned_data.get("referral_token", "")
            == self.initial.get("referral_token", "")
        )

    def refused(self, refusal):
        for name, errors in errors_of(refusal):
            # A new source may invalidate a proposal in a different group.
            if name not in self.fields and name in self._saved_groups:
                number, label = self._saved_groups[name]
                self.add_error(
                    "output_group", f"Check {label} in group {number}. {' '.join(errors)}"
                )
                continue
            for error in errors:
                if error not in self.errors.get(name or "__all__", ()):
                    self.add_error(name if name in self.fields else None, error)


class AmendmentReviewForm(SignForm):
    """Only the revision and its keyed review travel back with the fresh factors."""

    revision = forms.IntegerField(widget=forms.HiddenInput)
