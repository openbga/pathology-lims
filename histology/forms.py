"""Forms of the grossing bench: grossing a part with its blocks, adding blocks later, correcting a
gross description, withdrawing a block, adding gross photographs and filtering the queue."""

import re

from django import forms
from django.db.models import Max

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


# --- Microtomy ----------------------------------------------------------------------------------

SLIDES_PREFIX = "cut"


def _kinds(kinds):
    from .models import SlideKind

    return [(kind.value, SlideKind(kind).label) for kind in kinds]


STAIN_CHOICE = re.compile(r"([1-9][0-9]{0,18})\.([1-9][0-9]{0,9})")


def stain_choice(stain_id, sequence):
    """The value a stain option carries: the stain and the revision the page showed ("12.3")."""
    return f"{stain_id}.{sequence}"


def stain_choices():
    """The active stains as (value, label) options, each value naming the stain's current
    revision: the save is refused when the stain changed after the page was drawn."""
    from catalog.selectors import offered_stains

    rows = offered_stains().annotate(current=Max("revisions__sequence"))
    return [
        (stain_choice(stain.pk, stain.current), f"{stain.name} ({stain.code})")
        for stain in rows
        if stain.current
    ]


class StainField(forms.ChoiceField):
    """A stain and the revision the form showed for it, cleaned to (stain id, sequence). Any
    well-formed value is accepted here: whether the stain is still active and still at that
    revision is decided under its lock (histology.microtomy), with a message that says which."""

    def validate(self, value):
        forms.Field.validate(self, value)

    def to_python(self, value):
        value = super().to_python(value)
        if value in self.empty_values:
            return None
        found = STAIN_CHOICE.fullmatch(value)
        if found is None:
            raise forms.ValidationError("Choose a stain from the list.", code="invalid_choice")
        return int(found[1]), int(found[2])


class StainedForm(StyledForm, forms.Form):
    """A kind and a stain from the catalog, the default stain filled in. An unstained slide takes
    no stain: the stain posted with it is left out before it is read, so a stain retired or
    changed meanwhile does not hold up an unstained cut."""

    stain = StainField(
        required=False,
        label="Stain",
        help_text="From the laboratory's stain catalog. Leave it for an unstained slide.",
    )

    def __init__(self, data=None, *args, **kwargs):
        from catalog.selectors import default_stain

        if data is not None and data.get(self.add_prefix_of("kind", kwargs)) == "unstained":
            data = data.copy()
            data.pop(self.add_prefix_of("stain", kwargs), None)
        super().__init__(data, *args, **kwargs)
        choices = stain_choices()
        self.fields["stain"].choices = [("", "Choose a stain"), *choices]
        default = default_stain()
        if default is not None:
            self.fields["stain"].initial = next(
                (value for value, _label in choices if value.startswith(f"{default.pk}.")), None
            )

    @staticmethod
    def add_prefix_of(name, kwargs):
        prefix = kwargs.get("prefix")
        return f"{prefix}-{name}" if prefix else name

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("kind") == "unstained":
            cleaned["stain"] = None
        elif "stain" in cleaned and cleaned.get("kind") and cleaned["stain"] is None:
            self.add_error("stain", "Choose the stain.")
        return cleaned

    def stain_arguments(self):
        """The service's stain arguments: the stain and the revision the form showed."""
        chosen = self.cleaned_data.get("stain")
        if chosen is None:
            return {"stain": None, "stain_seen": None}
        return {"stain": chosen[0], "stain_seen": chosen[1]}


def refresh_stain(data, prefix=""):
    """For a form drawn again after any refusal: when the stain the person chose was changed after
    the page showed it, `data` with its stain option at the stain's current revision, and that
    revision, so the page says what changed (histology.microtomy.stain_changed) before the person
    can save it; otherwise `data` as posted and None. The claim is never moved without that
    message."""
    from catalog.selectors import current_revision

    name = f"{prefix}-stain" if prefix else "stain"
    found = STAIN_CHOICE.fullmatch(data.get(name) or "")
    if found is None:
        return data, None
    revision = current_revision(int(found[1]))
    if revision is None or str(revision.sequence) == found[2]:
        return data, None
    data = data.copy()
    data[name] = stain_choice(int(found[1]), revision.sequence)
    return data, revision


class CutForm(StainedForm):
    """Slides cut from one block: how many, of which kind. `first` is the number the form showed
    for the first of them (histology.microtomy refuses when it has moved)."""

    first = forms.IntegerField(widget=forms.HiddenInput, min_value=1, max_value=32767)
    count = forms.IntegerField(
        label="Slides", min_value=1, max_value=50, initial=1, help_text="How many slides to cut."
    )
    kind = forms.ChoiceField(label="Kind")

    def __init__(self, *args, **kwargs):
        from .models import BLOCK_KINDS

        super().__init__(*args, **kwargs)
        self.fields["kind"].choices = _kinds(BLOCK_KINDS)
        self.fields["kind"].initial = "initial"


class PreparationForm(CutForm):
    count = forms.IntegerField(
        label="Slides", min_value=1, max_value=50, initial=1, help_text="How many to make."
    )

    def __init__(self, *args, **kwargs):
        from .models import PART_KINDS

        super().__init__(*args, **kwargs)
        self.fields["kind"].choices = _kinds(PART_KINDS)
        self.fields["kind"].initial = "touch"


class CaseCutForm(StainedForm):
    """The first slides of every block of a case without slides: one kind for all of them."""

    kind = forms.ChoiceField(label="Kind")

    def __init__(self, *args, **kwargs):
        from .models import BLOCK_KINDS

        super().__init__(*args, **kwargs)
        self.fields["kind"].choices = _kinds(BLOCK_KINDS)
        self.fields["kind"].initial = "initial"


class BlockCountForm(StyledForm, forms.Form):
    block = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    first = forms.IntegerField(widget=forms.HiddenInput, min_value=1, max_value=32767)
    count = forms.IntegerField(
        label="Slides",
        min_value=0,
        max_value=50,
        initial=1,
        help_text="0 leaves this block for later.",
    )


BlockCounts = forms.formset_factory(
    BlockCountForm, extra=0, max_num=500, validate_max=True, absolute_max=500
)


class MicrotomyFilter(SearchFilter):
    priority = forms.ModelChoiceField(
        queryset=Priority.objects.none(), required=False, empty_label="Any priority"
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["priority"].queryset = Priority.objects.order_by(
            "-is_active", "position", "name", "pk"
        )
