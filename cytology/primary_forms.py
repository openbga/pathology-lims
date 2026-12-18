"""Sensitive choices and reasons for a case-wide screening entry."""

from django import forms

from cases.models import NARRATIVE_HELP
from core.forms import StyledForm

from .gynecology_forms import HistoryTextField
from .gynecology_models import REASON_MAX
from .models import PrimaryAction


class PrimaryForm(StyledForm, forms.Form):
    patient_information_fields = ("reason",)

    evidence = forms.CharField(max_length=64, widget=forms.HiddenInput)
    reason = HistoryTextField(
        label="Reason",
        max_length=REASON_MAX,
        help_text=NARRATIVE_HELP,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
    )

    higher_risk = forms.BooleanField(
        label="Mark higher risk",
        required=False,
        help_text=(
            "A mark requires a negative primary screening on this case and holds release "
            "for independent rescreening."
        ),
    )

    def __init__(
        self,
        data=None,
        *,
        action,
        review,
        evidence,
        interpretations,
        adequacies,
        selection=None,
    ):
        super().__init__(data, initial={"evidence": evidence})
        self.adequacy_names = {}
        if action == PrimaryAction.VOID or (selection and selection.mark_id):
            del self.fields["higher_risk"]
        if action == PrimaryAction.VOID:
            return
        self._prior_negative = bool(selection and selection.enrolled_by_id)
        self._negative_interpretations = {row.pk for row in interpretations if row.is_negative}
        if not self._prior_negative and not self._negative_interpretations:
            del self.fields["higher_risk"]
        if not review.head:
            del self.fields["reason"]
        previous = review.current if action == PrimaryAction.CORRECT else None
        self.fields["interpretation"] = self._choice(
            "Interpretation", interpretations, previous.interpretation if previous else None
        )
        prior_parts = {part.part_id: part.adequacy for part in previous.parts} if previous else {}
        for part in review.parts:
            if part.rejected:
                continue
            name = f"adequacy_{part.part_id}"
            self.adequacy_names[part.part_id] = name
            self.fields[name] = self._choice(
                f"Adequacy for part {part.designator}", adequacies, prior_parts.get(part.part_id)
            )
        self.order_fields(
            ["interpretation", *self.adequacy_names.values(), "higher_risk", "reason"]
        )

    def clean(self):
        values = super().clean()
        if (
            values.get("higher_risk")
            and values.get("interpretation")
            and not self._prior_negative
            and values["interpretation"] not in self._negative_interpretations
        ):
            self.add_error(
                "higher_risk", "A higher-risk mark requires a negative screening on this case."
            )
        return values

    @staticmethod
    def _choice(label, options, previous):
        """A compatible newer choice revision has the same catalog identity."""
        return forms.TypedChoiceField(
            label=label,
            choices=[("", "Choose an option"), *((row.pk, row.wording) for row in options)],
            initial=next(
                (row.pk for row in options if previous and row.choice_id == previous.choice_id),
                None,
            ),
            coerce=int,
            widget=forms.Select(attrs={"class": "form-select", "autocomplete": "off"}),
            error_messages={
                "invalid_choice": "Choose an option currently offered by the laboratory."
            },
        )

    def selections(self):
        return {
            "interpretation_id": self.cleaned_data.get("interpretation"),
            "adequacies": {pk: self.cleaned_data[name] for pk, name in self.adequacy_names.items()},
            "reason": self.cleaned_data.get("reason", ""),
            "higher_risk": self.cleaned_data.get("higher_risk", False),
        }
