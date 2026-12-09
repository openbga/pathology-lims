"""Forms of the grossing bench: grossing a part with its blocks, adding blocks later, correcting a
gross description, withdrawing a block, adding gross photographs and filtering the queue."""

from django import forms

from cases.uploads import RequisitionFiles
from catalog.models import CaseType, Priority
from core.forms import REASON_HELP, SearchFilter, StyledForm

from .models import Block, Grossing, Submission
from .services import MAX_BLOCKS_AT_ONCE

BLOCKS_PREFIX = "block"
TISSUE_KEPT = (("yes", "Yes, tissue is kept"), ("no", "No, none is kept"))


class GrossingForm(StyledForm, forms.Form):
    """What a part's grossing record says (gross a part; correct it with a reason)."""

    description = forms.CharField(
        label="Gross description",
        max_length=10000,
        widget=forms.Textarea(attrs={"rows": 8}),
        help_text=Grossing._meta.get_field("description").help_text,
    )
    submission = forms.ChoiceField(
        label="Submitted",
        choices=Submission.choices,
        widget=forms.RadioSelect,
    )
    tissue_kept = forms.ChoiceField(
        label="Tissue kept",
        choices=TISSUE_KEPT,
        widget=forms.RadioSelect,
        help_text=Grossing._meta.get_field("tissue_kept").help_text,
    )
    inking = forms.CharField(
        label="Inking",
        required=False,
        max_length=400,
        help_text=Grossing._meta.get_field("inking").help_text,
    )
    decalcification = forms.CharField(
        label="Decalcification",
        required=False,
        max_length=400,
        help_text=Grossing._meta.get_field("decalcification").help_text,
    )

    def details(self):
        data = self.cleaned_data
        return {
            "description": data["description"],
            "submission": data["submission"],
            "tissue_kept": data["tissue_kept"] == "yes",
            "inking": data["inking"],
            "decalcification": data["decalcification"],
        }


class CorrectionForm(GrossingForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    reason = forms.CharField(
        label="Reason for the correction",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=f"{REASON_HELP} Do not repeat the patient's name or identifiers here.",
    )


class BlockForm(StyledForm, forms.Form):
    # Not required here: a row left blank is no block (a part not submitted has none). The service
    # asks for at least one block when the part was submitted.
    content_note = forms.CharField(
        label="What it holds",
        required=False,
        max_length=200,
        help_text=Block._meta.get_field("content_note").help_text,
    )


class BaseBlocks(forms.BaseFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        # Rows are numbered as drawn (A1, A2 ...): an empty row before a filled one would move the
        # filled one's number, so empty rows may only come last.
        filled = [
            bool((form.cleaned_data or {}).get("content_note", "").strip()) for form in self.forms
        ]
        if any(later and not earlier for earlier, later in zip(filled, filled[1:], strict=False)):
            raise forms.ValidationError(
                "A block row is empty between filled ones. Fill it, or leave empty rows only at "
                "the end, so each block keeps the number shown."
            )

    def notes(self):
        """What each row's block holds, in order, leaving out blank rows."""
        return [
            note
            for form in self.forms
            if (note := (form.cleaned_data or {}).get("content_note", "").strip())
        ]


Blocks = forms.formset_factory(
    BlockForm,
    formset=BaseBlocks,
    extra=0,
    min_num=0,
    max_num=MAX_BLOCKS_AT_ONCE,
    validate_max=True,
    absolute_max=MAX_BLOCKS_AT_ONCE,
)


def blocks_formset(data=None, *, rows=1):
    """The blocks rows: bound to `data`, or `rows` empty rows."""
    if data is not None:
        return Blocks(data, prefix=BLOCKS_PREFIX)
    return Blocks(prefix=BLOCKS_PREFIX, initial=[{}] * rows)


def with_added_row(data):
    """`data` (a QueryDict) with one more blocks row, when the formset has room."""
    data = data.copy()
    total = Blocks(data, prefix=BLOCKS_PREFIX).total_form_count()
    if 0 <= total < MAX_BLOCKS_AT_ONCE:
        data[f"{BLOCKS_PREFIX}-TOTAL_FORMS"] = str(total + 1)
    return data


class AddBlocksForm(StyledForm, forms.Form):
    # The number the form showed for the first new block (histology.services.add_blocks).
    first_number = forms.IntegerField(widget=forms.HiddenInput, min_value=1, max_value=32767)


class WithdrawForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    reason = forms.CharField(
        label="Reason for withdrawing",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=f"{REASON_HELP} Do not repeat the patient's name or identifiers here.",
    )


class PhotographsForm(StyledForm, forms.Form):
    # Files named neutrally (File 1, File 2) on the page, even when a form is shown again.
    files = RequisitionFiles(
        label="Photographs",
        required=True,
        help_text="Photographs of the specimen as grossed. A photograph that shows a container's "
        "label is opened only by staff who may see patient information.",
    )


class QueueFilter(SearchFilter):
    case_type = forms.ModelChoiceField(
        queryset=CaseType.objects.none(),
        required=False,
        empty_label="Any case type",
        label="Case type",
    )
    priority = forms.ModelChoiceField(
        queryset=Priority.objects.none(), required=False, empty_label="Any priority"
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Every type and priority, retired ones too: older cases name them.
        self.fields["case_type"].queryset = CaseType.objects.order_by("-is_active", "name", "pk")
        self.fields["priority"].queryset = Priority.objects.order_by(
            "-is_active", "position", "name", "pk"
        )
