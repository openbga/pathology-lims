"""Forms carry the original review token into the locked service."""

from django import forms

from core.forms import REASON_HELP, StyledForm
from signout.forms import NarrativeField
from stain_runs.forms import reaction_field
from stain_runs.models import NAME_MAX, REFERENCE_MAX

from .models import REASON_MAX, Kind

REASON_WARNING = f"{REASON_HELP} Leave out patient names, identifiers and clinical details."


def reason_field():
    return NarrativeField(
        label="Reason",
        max_length=REASON_MAX,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text=REASON_WARNING,
    )


def reference_field(label, *, help_text=""):
    return forms.IntegerField(
        label=label,
        min_value=1,
        max_value=2**63 - 1,
        required=False,
        widget=forms.Select,
        help_text=help_text,
    )


class ReviewForm(StyledForm, forms.Form):
    token = forms.CharField(strip=False, max_length=512, widget=forms.HiddenInput)

    def clean(self):
        cleaned = super().clean()
        for name in self.fields:
            if len(self.data.getlist(name)) > 1:
                self.add_error(name, "Enter one value.")
        return cleaned


class OrderForm(ReviewForm):
    source = forms.CharField(label="Source", max_length=26, widget=forms.Select)
    kind = forms.ChoiceField(label="Kind of work", choices=[("", "Choose a kind"), *Kind.choices])
    revision_id = reference_field(
        "Stain revision",
        help_text="Choose a stain for the requested kind. Leave blank for an unstained slide.",
    )
    target_id = reference_field("Report version", help_text="Choose the report version to add to.")
    replaces_id = reference_field("Replaces order")
    reason = reason_field()

    def __init__(self, *args, signed, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["target_id"].required = signed
        self.fields["target_id"].error_messages["required"] = "Choose a report version."

    def show_options(self, options):
        self.fields["source"].widget.choices = [
            ("", "Choose material"),
            *(
                (row.key, row.label if row.block_id else f"{row.label} (direct slide)")
                for row in options.sources
            ),
        ]
        self.fields["revision_id"].widget.choices = [
            ("", "No stain"),
            *(
                (
                    row.pk,
                    f"{row.stain.name} ({row.stain.code}), {row.stain.kind_label}, "
                    f"revision {row.stain.sequence}",
                )
                for row in options.revisions
            ),
        ]
        self.fields["target_id"].widget.choices = [
            ("", "Choose a report version"),
            *((row.pk, row.number) for row in options.targets),
        ]
        self.fields["replaces_id"].widget.choices = [
            ("", "No replacement"),
            *((row.pk, row.number) for row in options.replacements),
        ]


class ReasonForm(ReviewForm):
    reason = reason_field()


class StartForm(ReviewForm):
    stainer = forms.CharField(
        max_length=NAME_MAX,
        help_text="Use the laboratory's stainer name.",
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )
    fluorescent = forms.TypedChoiceField(
        label="Is this run fluorescent?",
        choices=[("", "Choose Yes or No"), ("yes", "Yes"), ("no", "No")],
        coerce={"yes": True, "no": False}.__getitem__,
        empty_value=None,
        required=False,
    )


class ScanForm(ReviewForm):
    identifier = forms.CharField(
        label="Output identifier",
        strip=False,
        max_length=128,
        help_text="Scan or type the complete output identifier. Press Enter to check it.",
        widget=forms.TextInput(
            attrs={"autocomplete": "off", "autocorrect": "off", "spellcheck": "false"}
        ),
    )


def _reaction(label):
    field = reaction_field(label)
    field.required = False
    return field


class EndForm(ReviewForm):
    control_reference = forms.CharField(
        label="Control slide reference",
        max_length=REFERENCE_MAX,
        required=False,
        help_text="Leave blank if every applicable reaction is Missing. Exclude patient details.",
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )
    reaction = _reaction("Reaction")
    positive = _reaction("Positive reaction")
    negative = _reaction("Negative reaction")
