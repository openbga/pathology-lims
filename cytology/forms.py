"""Staff entries bound to the case, part or material and the evidence on screen."""

from django import forms

from cases.models import NARRATIVE_HELP
from core.forms import StyledForm
from histology.models import CYTOLOGY_KINDS
from signout.forms import NarrativeField

from .part_models import ADEQUACY_MAX, VOLUME_MAX, VOLUME_PATTERN
from .screen_models import INTERNAL_HELP, NOTES_MAX, REASON_MAX

PRIVATE_TEXT = {"autocomplete": "off", "spellcheck": "false"}


class EvidenceForm(StyledForm, forms.Form):
    evidence = forms.RegexField(r"\A[0-9a-f]{64}\Z", widget=forms.HiddenInput)


class PartDetailsForm(EvidenceForm):
    volume = forms.RegexField(
        r"\A" + VOLUME_PATTERN + r"\Z",
        required=False,
        max_length=VOLUME_MAX,
        widget=forms.NumberInput(attrs={"inputmode": "decimal", "unit": "mL"}),
        help_text=(
            "Optional. Enter zero or more, with up to 12 digits before the point and 6 after. "
            "The signed report does not copy this volume."
        ),
        error_messages={"invalid": "Enter a volume in mL using digits and a decimal point."},
    )
    adequacy = NarrativeField(
        required=False,
        max_length=ADEQUACY_MAX,
        widget=forms.Textarea(attrs={"rows": 3, **PRIVATE_TEXT}),
        help_text=(
            "Enter the laboratory's wording. Adequacy is required before screening and "
            "appears in the signed report. "
            f"{NARRATIVE_HELP}"
        ),
    )
    reason = NarrativeField(
        max_length=REASON_MAX,
        widget=forms.Textarea(attrs={"rows": 2, **PRIVATE_TEXT}),
        help_text=NARRATIVE_HELP,
    )

    def __init__(self, *args, correction=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not correction:
            del self.fields["reason"]


class DirectForm(EvidenceForm):
    kind = forms.ChoiceField(
        label="Preparation type",
        choices=[
            ("", "Select a preparation type"),
            *((kind.value, kind.label) for kind in CYTOLOGY_KINDS),
        ],
    )
    stain_revision_id = forms.TypedChoiceField(label="Stain revision", coerce=int)

    def __init__(self, *args, stains, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["stain_revision_id"].choices = [("", "Select a stain revision"), *stains]


class CellBlockForm(EvidenceForm):
    content_note = NarrativeField(
        label="What the block holds",
        max_length=200,
        widget=forms.Textarea(attrs={"rows": 2, **PRIVATE_TEXT}),
        help_text=NARRATIVE_HELP,
    )


class ScreeningForm(EvidenceForm):
    notes = NarrativeField(
        label="Screening notes",
        max_length=NOTES_MAX,
        required=False,
        widget=forms.Textarea(attrs={"rows": 4, **PRIVATE_TEXT}),
        help_text=f"The signed report does not copy screening notes. {INTERNAL_HELP}",
    )
    reason = NarrativeField(
        max_length=REASON_MAX,
        widget=forms.Textarea(attrs={"rows": 2, **PRIVATE_TEXT}),
        help_text=INTERNAL_HELP,
    )
    reviewed = forms.BooleanField(label="I reviewed the checked slides listed above")

    def __init__(self, *args, action, has_prior, **kwargs):
        super().__init__(*args, **kwargs)
        if not has_prior:
            del self.fields["reason"]
        if action == "void":
            del self.fields["notes"]
            del self.fields["reviewed"]

    def clean_reviewed(self):
        if self.data.get(self.add_prefix("reviewed")) != "on":
            raise forms.ValidationError("Confirm that you reviewed the checked slides above.")
        return True
