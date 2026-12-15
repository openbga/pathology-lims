"""Forms of the grossing bench (grossing a part with its blocks, adding blocks later, correcting a
gross description, withdrawing a block, adding gross photographs, filtering the queue), of
microtomy (cutting slides, cutting a rejected slide again) and of staining and checking (slides
ticked for a step, a slide by its identifier, rejecting a slide, sending a case back)."""

import re

from django import forms
from django.db.models import Max, OuterRef, Subquery

from cases.uploads import RequisitionFiles
from catalog.models import MARKER_KINDS, CaseType, Priority, StainRevision
from core.forms import REASON_HELP, SearchFilter, StyledForm
from core.ids import whole_number

from .models import Block, Grossing, Submission
from .services import MAX_BLOCK_NUMBER, MAX_BLOCKS_AT_ONCE

BLOCKS_PREFIX = "block"
TISSUE_KEPT = (("yes", "Yes, tissue is kept"), ("no", "No, none is kept"))


class GrossingForm(StyledForm, forms.Form):
    """What a part's grossing record says (gross a part; correct it with a reason)."""

    expected_procedure_id = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    # Older forms always started at 1. A part can now have cell blocks before grossing.
    first_number = forms.IntegerField(
        widget=forms.HiddenInput, required=False, min_value=1, max_value=MAX_BLOCK_NUMBER + 1
    )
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
    first_number = None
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


AHEAD = "yes"
OVER_LIMIT = "over"


def priority_order_field():
    """Priority order: only the rows whose priority comes before the default priority
    (catalog.selectors.ahead_of_default), the count a dashboard figure gives beside its own."""
    return forms.ChoiceField(
        label="Priority order",
        required=False,
        choices=(("", "Any priority order"), (AHEAD, "Ahead of the default priority")),
    )


class QueueFilter(SearchFilter):
    """The grossing queue's filters. In fixative longer than the limit needs the laboratory's
    Longest time in fixative before grossing (`fixative_limit`, whole hours, or None while it is
    not set): asked for while it is not set, it is an invalid filter, so the queue shows no rows
    rather than every case."""

    case_type = forms.ModelChoiceField(
        queryset=CaseType.objects.none(),
        required=False,
        empty_label="Any case type",
        label="Case type",
    )
    priority = forms.ModelChoiceField(
        queryset=Priority.objects.none(), required=False, empty_label="Any priority"
    )
    ahead = priority_order_field()
    fixative = forms.ChoiceField(
        label="Time in fixative",
        required=False,
        choices=(("", "Any time in fixative"), (OVER_LIMIT, "In fixative longer than the limit")),
    )

    def __init__(self, *args, fixative_limit=None, limit_text="", **kwargs):
        super().__init__(*args, **kwargs)
        self.fixative_limit = fixative_limit
        if limit_text:  # "24 hours", or "24 hours (demonstration value)" in the demonstration
            self.fields["fixative"].choices = [
                ("", "Any time in fixative"),
                (OVER_LIMIT, f"In fixative longer than the limit, {limit_text}"),
            ]
        # Every type and priority, retired ones too: older cases name them.
        self.fields["case_type"].queryset = CaseType.objects.order_by("-is_active", "name", "pk")
        self.fields["priority"].queryset = Priority.objects.order_by(
            "-is_active", "position", "name", "pk"
        )

    def clean_fixative(self):
        value = self.cleaned_data.get("fixative")
        if value and self.fixative_limit is None:
            raise forms.ValidationError(
                "The laboratory has not set a longest time in fixative before grossing."
            )
        return value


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
    choices = []
    for stain in rows:
        if stain.current:
            label = f"{stain.name} ({stain.code})"
            if stain.kind in MARKER_KINDS:
                label += f", revision {stain.current}"
            choices.append((stain_choice(stain.pk, stain.current), label))
    return choices


def stain_revision_choices():
    """Current revision IDs and labels for a direct slide's stain choice."""
    from catalog.selectors import offered_stains

    latest = StainRevision.objects.filter(stain_id=OuterRef("pk")).order_by("-sequence")
    rows = offered_stains().annotate(
        revision_id=Subquery(latest.values("pk")[:1]),
        sequence=Subquery(latest.values("sequence")[:1]),
    )
    return tuple(
        (pk, f"{name} ({code}), revision {sequence}")
        for pk, name, code, sequence in rows.values_list("revision_id", "name", "code", "sequence")
        if pk is not None
    )


NO_STAINS = "The stain catalog offers no stain."


class GynecologicSlideForm(StyledForm, forms.Form):
    evidence = forms.RegexField(r"\A[0-9a-f]{64}\Z", widget=forms.HiddenInput)
    stain_revision_id = forms.TypedChoiceField(label="Stain revision", coerce=int)

    def __init__(self, *args, stains, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["stain_revision_id"].choices = [("", "Select a stain revision"), *stains]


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

    def __init__(self, data=None, *args, offer_stains=True, **kwargs):
        from catalog.selectors import default_stain

        if data is not None and data.get(self.add_prefix_of("kind", kwargs)) == "unstained":
            data = data.copy()
            data.pop(self.add_prefix_of("stain", kwargs), None)
        super().__init__(data, *args, **kwargs)
        if not offer_stains:
            del self.fields["stain"]
            return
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


FIRST_SLIDES = "first_slides"
STAINING, CHECKING, CUTTING_AGAIN, SENT_BACK = "staining", "checking", "cutting_again", "sent_back"


class MicrotomyFilter(SearchFilter):
    priority = forms.ModelChoiceField(
        queryset=Priority.objects.none(), required=False, empty_label="Any priority"
    )
    ahead = priority_order_field()
    waiting = forms.ChoiceField(
        label="Waiting for",
        required=False,
        choices=(
            ("", "Any step"),
            (FIRST_SLIDES, "First slides"),
            (CUTTING_AGAIN, "Cutting again"),
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["priority"].queryset = Priority.objects.order_by(
            "-is_active", "position", "name", "pk"
        )


class RecutForm(StainedForm):
    """One slide cut again in place of a rejected slide: from the same block or part, as a recut
    (or the same preparation), with a stain, the rejected slide's offered. `first` is the number
    the form showed for it (histology.microtomy.cut_again refuses when it has moved). An unstained
    slide is cut again unstained. An order fixes the revision for its replacement."""

    first = forms.IntegerField(widget=forms.HiddenInput, min_value=1, max_value=32767)

    def __init__(
        self,
        data=None,
        *args,
        unstained=False,
        stain_id=None,
        order_claim="",
        sequence=None,
        **kwargs,
    ):
        super().__init__(data, *args, offer_stains=not (unstained or order_claim), **kwargs)
        self.unstained = unstained
        self.no_stain_offered = False
        self.order_claim = order_claim
        if order_claim:
            self.fields["ordered"] = forms.CharField(widget=forms.HiddenInput, initial=order_claim)
            self.order_sequence = sequence
            self.order_stain = stain_id
            return
        if unstained:
            return
        # Only the "Choose a stain" placeholder: the catalog offers no stain to choose.
        self.no_stain_offered = len(self.fields["stain"].choices) <= 1
        self.fields[
            "stain"
        ].help_text = "From the laboratory's stain catalog; the rejected slide's stain is offered."
        if stain_id is not None:
            same = next(
                (
                    value
                    for value, _label in self.fields["stain"].choices
                    if value.startswith(f"{stain_id}.")
                ),
                None,
            )
            if same is not None:
                self.fields["stain"].initial = same
            else:
                # The rejected slide's stain is no longer offered: nothing is chosen for the
                # person, so a different stain is recorded only when they choose it.
                self.fields["stain"].initial = None
                self.fields["stain"].help_text = (
                    "The rejected slide's stain is no longer offered in the stain catalog: choose "
                    "the stain for the new slide."
                )

    def clean(self):
        cleaned = forms.Form.clean(self)
        if not self.unstained and "stain" in cleaned and cleaned["stain"] is None:
            self.add_error("stain", "Choose the stain.")
        return cleaned

    def stain_arguments(self):
        if self.order_claim:
            return {"stain": self.order_stain, "stain_seen": self.order_sequence}
        if self.unstained:
            return {"stain": None, "stain_seen": None}
        return super().stain_arguments()


# --- Staining and checking ----------------------------------------------------------------------


class SlideIdsField(forms.Field):
    """The slides ticked on the page, as ids. Whether each is a slide of the case and ready for the
    step is decided under the case lock (histology.checking), with a message naming the slide."""

    widget = forms.MultipleHiddenInput

    def to_python(self, value):
        if value in self.empty_values:
            return []
        if isinstance(value, str):
            value = [value]
        ids = []
        for raw in value:
            number = whole_number(raw)
            if number is None:
                raise forms.ValidationError("Choose slides from the list.", code="invalid")
            ids.append(number)
        return ids

    def validate(self, value):
        if self.required and not value:
            raise forms.ValidationError("Choose at least one slide.", code="required")


class SlideStepForm(StyledForm, forms.Form):
    """Slides ticked for one step (recorded stained, or checked)."""

    slides = SlideIdsField()


class ScanForm(StyledForm, forms.Form):
    """One slide checked by its identifier, typed or read by a barcode scanner acting as a
    keyboard (it types the label and presses Enter)."""

    identifier = forms.CharField(
        label="Slide identifier",
        max_length=60,
        widget=forms.TextInput(
            attrs={"autocomplete": "off", "autocapitalize": "characters", "spellcheck": "false"}
        ),
        help_text="Type or scan the slide's label, for example S26-000123-A1-1 or A1-1, then "
        "press Enter. The slide is recorded checked against its part or block.",
    )


CUT_AGAIN = (("yes", "Yes, cut it again"), ("no", "No, do not cut it again"))


class RejectForm(StyledForm, forms.Form):
    def __init__(self, *args, recut=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not recut:
            field = self.fields["to_cut_again"]
            field.initial = "no"
            field.choices = [CUT_AGAIN[1]]
            field.help_text = "This received slide has no source block for a local recut."

    expected_revision = forms.IntegerField(
        widget=forms.HiddenInput, min_value=1, max_value=2**31 - 1
    )
    seen_controls = forms.RegexField(
        r"\A[0-9a-f]{64}\Z", widget=forms.HiddenInput, strip=False, max_length=64
    )
    reason = forms.CharField(
        label="Reason for rejecting",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="What is wrong with the slide, for example a folded or torn section, the wrong "
        f"label, or a broken slide. {REASON_HELP} Do not repeat the patient's name or "
        "identifiers here.",
    )
    to_cut_again = forms.ChoiceField(
        label="Cut it again",
        choices=CUT_AGAIN,
        initial="yes",
        widget=forms.RadioSelect,
        help_text="A slide to cut again holds the case in histology until it is cut again. "
        "Choose no when it is not to be replaced, for example when the block is exhausted, and "
        "say why in the reason.",
    )

    def clean(self):
        cleaned = super().clean()
        if hasattr(self.data, "getlist"):
            for name in self.fields:
                if len(self.data.getlist(self.add_prefix(name))) > 1:
                    self.add_error(name, "Submit only one value.")
        revision = cleaned.get("expected_revision")
        if revision is not None and str(revision) != str(self["expected_revision"].data):
            self.add_error("expected_revision", "Invalid revision.")
        return cleaned


class SendBackForm(StyledForm, forms.Form):
    # The case's send-back steps when the form was drawn (histology.checking.handoffs).
    seen_handoffs = forms.IntegerField(widget=forms.HiddenInput, min_value=0, max_value=2**31 - 1)
    # The case's histology work when the form was drawn (histology.checking.histology_work).
    seen_work = forms.IntegerField(widget=forms.HiddenInput, min_value=0, max_value=2**63 - 1)
    reason = forms.CharField(
        label="Reason for sending it back",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="What histology is to do, for example a missing or broken slide, or slides "
        f"that do not match their block. {REASON_HELP} Do not repeat the patient's name or "
        "identifiers here.",
    )


class ReadyAgainForm(StyledForm, forms.Form):
    send_back = forms.IntegerField(widget=forms.HiddenInput, min_value=1)


class StainingFilter(MicrotomyFilter):
    waiting = forms.ChoiceField(
        label="Waiting for",
        required=False,
        choices=(
            ("", "Any step"),
            (STAINING, "Staining"),
            (CHECKING, "Checking"),
            (CUTTING_AGAIN, "Cutting again"),
            (SENT_BACK, "Sent back"),
        ),
    )
