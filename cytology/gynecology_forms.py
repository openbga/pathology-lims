"""Forms for transcribing and correcting gynecologic requisition history."""

from django import forms
from django.forms.formsets import DELETION_FIELD_NAME

from cases.models import NARRATIVE_HELP
from core.forms import StyledForm

from .gynecology import PREPARATION_CHOICES, TEXT_FIELDS
from .gynecology_models import LABEL_MAX, OTHER_MAX, REASON_MAX, TEXT_MAX

OTHER_HISTORY_PREFIX = "other-history"
METHOD_LABELS = dict(PREPARATION_CHOICES)


class HistoryTextField(forms.CharField):
    def to_python(self, value):
        # A browser sends textarea line endings as CRLF. Count the stored line endings.
        return super().to_python(value).replace("\r\n", "\n").replace("\r", "\n")


def history_answer(label, *, help_text=""):
    return HistoryTextField(
        label=label,
        required=False,
        max_length=TEXT_MAX,
        help_text=help_text,
        widget=forms.Textarea(attrs={"rows": 2, "autocomplete": "off"}),
    )


class GynecologicAnswers(forms.Form):
    last_menstrual_period = history_answer(
        "Last menstrual period", help_text="Enter it as supplied on the requisition."
    )
    prior_abnormal_reports = history_answer("Prior abnormal reports")
    treatment = history_answer("Prior treatment")
    biopsy = history_answer("Prior biopsy")
    adjunct_tests = history_answer(
        "Requested adjunct tests", help_text="Records the request as text."
    )

    @property
    def gynecology_fields(self):
        return [self[name] for name in TEXT_FIELDS]


class OtherHistoryForm(StyledForm, forms.Form):
    patient_information_fields = ("label", "value", DELETION_FIELD_NAME)

    label = forms.CharField(
        label="History label",
        required=False,
        max_length=LABEL_MAX,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )
    value = history_answer("History answer")

    def clean(self):
        data = super().clean()
        if data.get(DELETION_FIELD_NAME):
            # Keep the submitted values on a redraw so the operator can uncheck Remove.
            self.errors.clear()
        elif data.get("value") and not data.get("label") and "label" not in self.errors:
            self.add_error("label", "Give the history field a label.")
        return data


class BaseOtherHistory(forms.BaseFormSet):
    deletion_widget = forms.CheckboxInput(attrs={"class": "form-check-input"})

    def add_fields(self, form, index):
        super().add_fields(form, index)
        form.fields[DELETION_FIELD_NAME].label = "Remove"

    def has_answers(self):
        return any(
            not row[DELETION_FIELD_NAME].value()
            and any((row[name].value() or "").strip() for name in ("label", "value"))
            for row in self
        )

    def answers(self):
        return [
            {"label": row["label"], "value": row["value"]}
            for row in self.cleaned_data
            if row.get("label") and not row.get(DELETION_FIELD_NAME)
        ]


OtherHistory = forms.formset_factory(
    OtherHistoryForm,
    formset=BaseOtherHistory,
    extra=1,
    max_num=OTHER_MAX,
    validate_max=True,
    absolute_max=OTHER_MAX,
    can_delete=True,
)


class GynecologyHistoryForm(StyledForm, GynecologicAnswers):
    patient_information_fields = (*TEXT_FIELDS, "reason")

    evidence = forms.CharField(max_length=64, widget=forms.HiddenInput)
    reason = HistoryTextField(
        label="Reason for the correction",
        max_length=REASON_MAX,
        help_text=NARRATIVE_HELP,
        widget=forms.Textarea(attrs={"rows": 2, "autocomplete": "off"}),
    )

    def __init__(self, data=None, *, history):
        entry = history.current
        initial = {name: getattr(entry, name) for name in TEXT_FIELDS} if entry else {}
        super().__init__(data, initial={**initial, "evidence": history.evidence})
        if entry is None:
            del self.fields["reason"]
        self.parts = history.parts
        self.preparation_fields = {}
        for part in self.parts:
            if not part.fixed:
                name = f"preparation_{part.part_id}"
                self.fields[name] = forms.ChoiceField(
                    label=f"Preparation for part {part.designator}",
                    choices=(("", "Choose preparation"), *PREPARATION_CHOICES),
                    initial=part.preparation,
                    widget=forms.Select(attrs={"class": "form-select"}),
                )
                self.preparation_fields[part.part_id] = self[name]

    @property
    def part_rows(self):
        return [
            (part, self.preparation_fields.get(part.part_id), METHOD_LABELS.get(part.preparation))
            for part in self.parts
        ]

    def values(self, other_history):
        return {
            **{name: self.cleaned_data[name] for name in TEXT_FIELDS},
            "evidence": self.cleaned_data["evidence"],
            "reason": self.cleaned_data.get("reason", ""),
            "other_history": other_history.answers(),
            "preparations": {
                part.part_id: (
                    part.preparation
                    if part.fixed
                    else self.cleaned_data[self.preparation_fields[part.part_id].name]
                )
                for part in self.parts
                if not part.rejected or part.preparation
            },
        }
