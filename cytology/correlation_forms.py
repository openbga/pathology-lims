"""The supervisor's decision and, when needed, selection for a report amendment."""

from django import forms

from core.forms import REASON_HELP, StyledForm
from reports.amendment_forms import selected_category
from reports.models import AMENDMENT_REASON_MAX
from signout.forms import NarrativeField

from .correlation_models import CAUSE_MAX, REASON_MAX
from .models import CorrelationKind, CorrelationOutcome

NEEDS_AMENDMENT_AUTHORITY = (
    "A pathologist with Can supervise cytology and Can sign out cases must record a discrepancy "
    "affecting current care and open the amendment."
)
NEEDS_CATEGORY = "Ask a supervisor to set up an amendment category before opening a new draft."
NO_IDENTIFIERS = "Leave out the patient's name and identifiers."
DISCREPANCIES = {CorrelationOutcome.MINOR, CorrelationOutcome.MAJOR}


def _narrative(label, limit, help_text):
    return NarrativeField(
        label=label,
        required=False,
        max_length=limit,
        help_text=f"{help_text} {NO_IDENTIFIERS}",
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
    )


class CorrelationActionForm(StyledForm, forms.Form):
    patient_information_fields = (
        "evidence",
        "outcome",
        "cause",
        "affects_care",
        "reason",
        "target_id",
        "category",
        "amendment_reason",
        "reuse_draft",
    )

    evidence = forms.CharField(
        widget=forms.HiddenInput(attrs={"autocomplete": "off"}), min_length=64, max_length=64
    )
    outcome = forms.ChoiceField(label="Outcome")
    cause = _narrative(
        "Cause or reason",
        CAUSE_MAX,
        "Enter the cause of a discrepancy or the reason the cases are unrelated. "
        "For agreement, a note is optional.",
    )
    affects_care = forms.TypedChoiceField(
        label="Affects current care",
        required=False,
        choices=(("", "Choose for a discrepancy"), ("yes", "Yes"), ("no", "No")),
        coerce=lambda value: value == "yes",
        empty_value=None,
        help_text="Make this decision independently of the discrepancy outcome.",
    )
    reason = _narrative("Correction reason", REASON_MAX, REASON_HELP)
    target_id = forms.TypedChoiceField(
        label="Affected report", required=False, coerce=int, empty_value=None
    )
    category = forms.ChoiceField(
        label="Amendment category",
        required=False,
        help_text="For a new draft. The category appears on the amended report.",
    )
    amendment_reason = _narrative(
        "Client-visible amendment reason",
        AMENDMENT_REASON_MAX,
        "For a new draft. Explain the correction for the amended report.",
    )
    reuse_draft = forms.BooleanField(label="Resume my existing draft unchanged", required=False)

    def __init__(self, data=None, *, reading, categories=()):
        super().__init__(data, initial={"evidence": reading.evidence})
        self.reading = reading
        histology = reading.kind == CorrelationKind.HISTOLOGY
        self.fields["outcome"].choices = [
            ("", "Choose an outcome"),
            *(
                (value, label)
                for value, label in CorrelationOutcome.choices
                if histology or value != CorrelationOutcome.UNRELATED
            ),
        ]
        if reading.head:
            self.fields["reason"].required = True
        else:
            del self.fields["reason"]

        sides = (reading.trigger, reading.peer) if histology else (reading.peer,)
        self.blocked_reports = [side.source.number for side in sides if side.amendment_blocked]
        self.targets = {
            side.source.pk: side
            for side in sides
            if reading.can_amend and not side.amendment_blocked
        }
        can_open = any(not side.draft_id for side in self.targets.values())
        options = (
            [
                (selected_category(pk, revision), f"{name} ({code})")
                for pk, revision, name, code in categories
            ]
            if can_open
            else []
        )
        self.category_notice = NEEDS_CATEGORY if can_open and not options else ""
        if options:
            self.fields["category"].choices = [("", "Choose a category"), *options]
        else:
            for field_name in ("category", "amendment_reason"):
                del self.fields[field_name]

        if self.targets and histology:
            self.fields["target_id"].choices = [
                ("", "Choose the affected report"),
                *((side.source.pk, side.source.number) for side in self.targets.values()),
            ]
        else:
            del self.fields["target_id"]

        if not any(side.draft_id for side in self.targets.values()):
            del self.fields["reuse_draft"]

    def clean(self):
        cleaned = super().clean()
        outcome = cleaned.get("outcome")
        if outcome in DISCREPANCIES:
            if not cleaned.get("cause") and "cause" not in self.errors:
                self.add_error("cause", "Enter the cause of the discrepancy.")
            if cleaned.get("affects_care") is None and "affects_care" not in self.errors:
                self.add_error("affects_care", "Choose Yes or No.")
        elif outcome:
            if outcome == CorrelationOutcome.UNRELATED and not cleaned.get("cause"):
                if "cause" not in self.errors:
                    self.add_error("cause", "Enter the reason the cases are unrelated.")
            if cleaned.get("affects_care") is not None:
                self.add_error("affects_care", "Leave this choice empty for this outcome.")

        if outcome in DISCREPANCIES and cleaned.get("affects_care") is True:
            self._clean_amendment(cleaned)
        else:
            for name in ("target_id", "category", "amendment_reason", "reuse_draft"):
                if cleaned.get(name):
                    self.add_error(name, "Clear this field when no amendment is needed.")
        return cleaned

    def _clean_amendment(self, cleaned):
        if not self.reading.can_amend:
            self.add_error("affects_care", NEEDS_AMENDMENT_AUTHORITY)
            return
        if not self.targets:
            self.add_error(
                "affects_care",
                "Ask a reviewer who can amend the affected report to record this decision.",
            )
            return
        if "target_id" not in self.fields:
            cleaned["target_id"] = self.reading.peer.source.pk
        side = self.targets.get(cleaned.get("target_id"))
        if side is None:
            if "target_id" not in self.errors:
                self.add_error("target_id", "Choose the affected report.")
            return

        if side.draft_id:
            if not cleaned.get("reuse_draft"):
                self.add_error("reuse_draft", "Confirm that you want to resume your draft.")
            for name in ("category", "amendment_reason"):
                if cleaned.get(name):
                    self.add_error(name, "Clear this field to resume your existing draft.")
        else:
            if self.category_notice:
                self.add_error("affects_care", self.category_notice)
                return
            if cleaned.get("reuse_draft"):
                self.add_error(
                    "reuse_draft", "Clear this choice to open a new draft for this report."
                )
            for name, message in (
                ("category", "Choose an amendment category."),
                ("amendment_reason", "Enter the client-visible amendment reason."),
            ):
                if not cleaned.get(name) and name not in self.errors:
                    self.add_error(name, message)

    def selection(self):
        values = self.cleaned_data.copy()
        category = values.pop("category", "")
        if category:
            category_id, revision = map(int, category.split(":"))
            values.update(category_id=category_id, category_revision=revision)
        return values
