"""Forms of the reference list pages. Each kind has a create form (with its code) and an edit form
(without it: a code never changes, so the record page shows it instead), plus a reason and the
revision the page was drawn from."""

from django import forms
from django.core import signing
from django.db.models import Value
from django.db.models.functions import Lower

from core.forms import REASON_HELP, ActiveFilter, GroupedForm, StyledForm
from reports.models import AmendmentCategory, RemoteSite
from requisitions.models import DeficiencyReason

from .models import (
    MARKER_FIELDS,
    MARKER_KINDS,
    CaseKind,
    CaseType,
    Fixative,
    GynecologyChoice,
    GynecologyKind,
    MarkerChoice,
    MarkerPanel,
    Priority,
    Procedure,
    SexValue,
    Stain,
    StainKind,
    StainRevision,
)
from .revisions import frozen
from .services import normalise_code


class CodeField(forms.CharField):
    """A code as it is stored: spaces removed and letters as capitals before the model's checks,
    so `surg` is checked, and saved, as SURG."""

    def to_python(self, value):
        return normalise_code(super().to_python(value))


def _reason_field():
    return forms.CharField(
        label="Reason for change", help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2})
    )


def _retire_help(noun):
    return (
        f"Clear to retire the {noun}. It stays on the records that use it and is no longer "
        "offered for new ones."
    )


class StatusFilter(ActiveFilter):
    active = forms.ChoiceField(
        required=False,
        choices=[("", "All statuses"), ("all", "All"), ("yes", "Active"), ("no", "Retired")],
        label="Status",
    )


class CaseTypeFilter(StatusFilter):
    kind = forms.ChoiceField(
        required=False, choices=[("", "Any kind"), *CaseKind.choices], label="Kind"
    )


class CaseTypeForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        (
            "Case type",
            (
                ("name", "col-md-8"),
                ("code", "col-md-4"),
                ("kind", "col-md-8"),
                ("prefix", "col-md-4"),
            ),
        ),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = CaseType
        fields = ["name", "code", "kind", "prefix"]
        field_classes = {"code": CodeField, "prefix": CodeField}
        help_texts = {
            "kind": "Change to or from cytology only before the first case. Switch between "
            "Surgical pathology and Consultation only before the first signed report, "
            "consultation with outside material or intraoperative consultation receipt on any "
            "case of this type. A voided receipt still counts."
        }


class CaseTypeEditForm(CaseTypeForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(CaseTypeForm.Meta):
        fields = ["name", "kind", "prefix", "is_active"]
        help_texts = {**CaseTypeForm.Meta.help_texts, "is_active": _retire_help("case type")}


class ProcedureForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        ("Procedure", (("name", "col-md-8"), ("code", "col-md-4"))),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = Procedure
        fields = ["name", "code"]
        field_classes = {"code": CodeField}


class ProcedureEditForm(ProcedureForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(ProcedureForm.Meta):
        fields = ["name", "is_active"]
        help_texts = {"is_active": _retire_help("procedure")}


class FixativeForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        ("Fixative", (("name", "col-md-8"), ("code", "col-md-4"))),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = Fixative
        fields = ["name", "code"]
        field_classes = {"code": CodeField}


class FixativeEditForm(FixativeForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(FixativeForm.Meta):
        fields = ["name", "is_active"]
        help_texts = {"is_active": _retire_help("fixative")}


class MarkedListForm(GroupedForm, StyledForm, forms.ModelForm):
    """A list with one marked record: marking this record moves the mark (catalog.services), so
    the mark's uniqueness is not a form error."""

    mark = ""

    def _get_validation_exclusions(self):
        return {*super()._get_validation_exclusions(), self.mark}


class PriorityForm(MarkedListForm):
    mark = "is_default"
    groups = (
        ("Priority", (("name", "col-md-8"), ("code", "col-md-4"), ("position", "col-md-4"))),
        ("Default", (("is_default", "col-12"),)),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = Priority
        fields = ["name", "code", "position", "is_default"]
        field_classes = {"code": CodeField}
        labels = {"is_default": "Default for new cases"}


class PriorityEditForm(PriorityForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(PriorityForm.Meta):
        fields = ["name", "position", "is_default", "is_active"]
        help_texts = {
            "is_default": "Chosen for a new case unless someone picks another. Marking this "
            "priority moves the mark here; to move it away, mark another priority.",
            "is_active": _retire_help("priority") + " The default priority cannot be retired.",
        }


class SexValueForm(MarkedListForm):
    mark = "means_unknown"
    groups = (
        ("Sex value", (("name", "col-md-8"), ("code", "col-md-4"), ("position", "col-md-4"))),
        ("Unknown", (("means_unknown", "col-12"),)),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = SexValue
        fields = ["name", "code", "position", "means_unknown"]
        field_classes = {"code": CodeField}


class SexValueEditForm(SexValueForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(SexValueForm.Meta):
        fields = ["name", "position", "means_unknown", "is_active"]
        help_texts = {
            "means_unknown": "The value given when a patient's sex is not known or not stated. "
            "Marking this value moves the mark here; to move it away, mark another value.",
            "is_active": _retire_help("sex value") + " The value that means unknown cannot be "
            "retired.",
        }


class StainFilter(StatusFilter):
    kind = forms.ChoiceField(
        required=False, choices=[("", "Any kind"), *StainKind.choices], label="Kind"
    )


class StainForm(MarkedListForm):
    mark = "is_default"
    groups = (
        (
            "Stain or procedure",
            (
                ("name", "col-md-8"),
                ("code", "col-md-4"),
                ("kind", "col-md-8"),
                ("needs_control", "col-12"),
                ("note", "col-12"),
            ),
        ),
        (
            "Marker details for IHC and ISH",
            (("clone", "col-md-6"), ("supplier", "col-md-6"), ("protocol_note", "col-12")),
        ),
        ("Default", (("is_default", "col-12"),)),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = Stain
        fields = ["name", "code", "kind", "needs_control", "note", *MARKER_FIELDS, "is_default"]
        field_classes = {"code": CodeField}
        widgets = {
            "note": forms.Textarea(attrs={"rows": 3}),
            "protocol_note": forms.Textarea(attrs={"rows": 3}),
        }
        help_texts = {
            "protocol_note": "Internal setup note. Leave out patient details.",
        }

    def clean(self):
        data = super().clean()
        if data.get("kind") and data["kind"] not in MARKER_KINDS:
            for name in MARKER_FIELDS:
                if data.get(name):
                    self.add_error(
                        name, "Clear this field before choosing a kind other than IHC or ISH."
                    )
        return data


class StainEditForm(StainForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(StainForm.Meta):
        fields = [
            "name",
            "kind",
            "needs_control",
            "note",
            *MARKER_FIELDS,
            "is_default",
            "is_active",
        ]
        help_texts = {
            **StainForm.Meta.help_texts,
            "is_default": "Ordered on a new block unless someone picks another. Marking this "
            "stain moves the mark here; to move it away, mark another stain.",
            "is_active": _retire_help("stain") + " The default stain cannot be retired.",
        }


class MarkerReferenceForm(GroupedForm, StyledForm, forms.ModelForm):
    """Only active entries reserve their name. Keep duplicate feedback on the name field."""

    def clean(self):
        data = super().clean()
        if data.get("name") and data.get("is_active", True):
            model = self._meta.model
            names = model.objects.filter(is_active=True).alias(folded_name=Lower("name"))
            if (
                names.filter(folded_name=Lower(Value(data["name"])))
                .exclude(pk=self.instance.pk)
                .exists()
            ):
                self.add_error("name", self.duplicate_name)
        return data


class MarkerChoiceForm(MarkerReferenceForm):
    duplicate_name = "Another active marker result already has this name."
    groups = (
        (
            "Marker result choice",
            (("name", "col-md-8"), ("code", "col-md-4"), ("position", "col-md-4")),
        ),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = MarkerChoice
        fields = ["name", "code", "position"]
        field_classes = {"code": CodeField}


class MarkerChoiceEditForm(MarkerChoiceForm):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = _reason_field()
    reason.help_text = f"{REASON_HELP} Leave out patient details."

    class Meta(MarkerChoiceForm.Meta):
        fields = ["name", "position", "is_active"]
        help_texts = {"is_active": _retire_help("choice") + " Recorded results keep their wording."}


class MarkerPanelForm(MarkerReferenceForm):
    """Enter a distinct position for each selected marker, in ascending order."""

    duplicate_name = "Another active marker panel already has this name."
    evidence_salt = "catalog.marker-panel-options"
    option_prefix = "marker_position_"
    evidence_error = "The marker list could not be verified. Reload and review the panel."
    marker_evidence = forms.CharField(widget=forms.HiddenInput, label="Reviewed markers")
    groups = (
        ("Marker panel", (("name", "col-md-8"), ("code", "col-md-4"))),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = MarkerPanel
        fields = ["name", "code"]
        field_classes = {"code": CodeField}

    def __init__(self, *args, actor_id, offered=(), members=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.binding = [actor_id, self.instance.pk]
        if self.is_bound:
            # A refused POST keeps its original choices and their signed counts, even if the
            # available markers have since changed. Never issue fresh evidence on a POST.
            try:
                binding, self.reviewed_revision, self.reviewed, needs_review = signing.loads(
                    self.data.get("marker_evidence", ""), salt=self.evidence_salt
                )
                if binding != self.binding:
                    raise signing.BadSignature
            except signing.BadSignature, ValueError:
                self.reviewed_revision, self.reviewed = None, {}
                self.evidence_valid = False
                needs_review = False
            else:
                self.evidence_valid = True
            by_id = StainRevision.objects.in_bulk(int(pk) for pk in self.reviewed)
            offered = [by_id[int(pk)] for pk in self.reviewed if int(pk) in by_id]
        else:
            self.reviewed_revision = self.instance.revision if self.instance.pk else None
            self.reviewed = {str(row.pk): row.retirements for row in offered}
            needs_review = any(row.status != "current" for row in members)
            self.initial["marker_evidence"] = signing.dumps(
                [self.binding, self.reviewed_revision, self.reviewed, needs_review],
                salt=self.evidence_salt,
                compress=True,
            )
            self.evidence_valid = True
        if needs_review:
            self.fields["review_order"] = forms.BooleanField(
                required=False,
                label="Confirm revised marker order",
                help_text="Check the saved markers and confirm the order you entered before "
                "saving an active panel.",
                widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
            )
        positions = {
            row.stain_revision.pk: row.position for row in members if row.status == "current"
        }
        self.option_ids = {}
        for row in offered:
            name = f"{self.option_prefix}{row.pk}"
            stain = frozen(row)
            self.option_ids[name] = row.pk
            self.fields[name] = forms.IntegerField(
                label=f"{stain.name} ({stain.code}), revision {row.sequence}",
                help_text=stain.kind_label,
                required=False,
                min_value=1,
                initial=positions.get(row.pk),
                widget=forms.NumberInput(attrs={"class": "form-control"}),
            )

    @property
    def marker_fields(self):
        return [self[name] for name in self.option_ids]

    def clean(self):
        data = super().clean()
        if (
            not self.evidence_valid
            or data.get("expected_revision") != self.reviewed_revision
            or any(
                key.startswith(self.option_prefix) and key not in self.option_ids
                for key in self.data
            )
        ):
            self.add_error("marker_evidence", self.evidence_error)
            return data
        if data.get("is_active") is False:
            # Retirement keeps the last saved membership, even if it contains stale markers.
            return data
        if "review_order" in self.fields and not data.get("review_order"):
            self.add_error("review_order", "Confirm the revised marker order.")
        selected = {}
        for name, pk in self.option_ids.items():
            position = data.pop(name, None)
            if position is not None:
                if position in selected:
                    self.add_error(name, "Use each position only once.")
                selected[position] = pk
        if not selected:
            self.add_error(None, "Enter a position for at least one marker.")
        ids = [selected[position] for position in sorted(selected)]
        data["member_revision_ids"] = ids
        data["expected_retirements"] = [self.reviewed[str(pk)] for pk in ids]
        return data

    def service_data(self):
        return {
            name: value
            for name, value in self.cleaned_data.items()
            if name not in {"marker_evidence", "review_order"} and name not in self.option_ids
        }


class MarkerPanelEditForm(MarkerPanelForm):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = _reason_field()
    reason.help_text = f"{REASON_HELP} Leave out patient details."

    class Meta(MarkerPanelForm.Meta):
        fields = ["name", "is_active"]
        help_texts = {
            "is_active": "Clear to retire this panel and keep its saved marker order. "
            "To save a new order, keep the panel active.",
        }


class DeficiencyReasonForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        ("Deficiency reason", (("name", "col-md-8"), ("code", "col-md-4"))),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = DeficiencyReason
        fields = ["name", "code"]
        field_classes = {"code": CodeField}


class DeficiencyReasonEditForm(DeficiencyReasonForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = _reason_field()
    reason.help_text = "Kept in history. Leave out patient names and identifiers."

    class Meta(DeficiencyReasonForm.Meta):
        fields = ["name", "is_active"]
        help_texts = {
            "is_active": "Clear to retire this reason. Existing deficiencies keep their wording.",
        }


class AmendmentCategoryForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        ("Amendment category", (("name", "col-md-8"), ("code", "col-md-4"))),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = AmendmentCategory
        fields = ["name", "code"]
        field_classes = {"code": CodeField}


class AmendmentCategoryEditForm(AmendmentCategoryForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = _reason_field()
    reason.help_text = "Kept in setup history. Leave out names and identifying details."

    class Meta(AmendmentCategoryForm.Meta):
        fields = ["name", "is_active"]
        help_texts = {
            "is_active": "Clear to retire this category. Signed reports keep their wording.",
        }


class RemoteSiteForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        (
            "Remote site",
            (("name", "col-md-8"), ("code", "col-md-4"), ("location", "col-12")),
        ),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = RemoteSite
        fields = ["name", "code", "location"]
        field_classes = {"code": CodeField}
        widgets = {"location": forms.Textarea(attrs={"rows": 3})}


class RemoteSiteEditForm(RemoteSiteForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(RemoteSiteForm.Meta):
        fields = ["name", "location", "is_active"]
        help_texts = {
            "location": "Correct the address here. If people now work somewhere else, retire this "
            "site and add a new one, so that earlier reports keep their meaning.",
            "is_active": "Clear to retire this site. Signed reports keep its code.",
        }


class GynecologyChoiceFilter(StatusFilter):
    kind = forms.ChoiceField(
        required=False, choices=[("", "Either list"), *GynecologyKind.choices], label="List"
    )


class GynecologyChoiceForm(GroupedForm, StyledForm, forms.ModelForm):
    is_unsatisfactory = forms.TypedChoiceField(
        label="Unsatisfactory",
        required=False,
        choices=(("", "Unclassified"), ("yes", "Yes"), ("no", "No")),
        coerce=lambda value: value == "yes",
        empty_value=None,
        error_messages={"invalid_choice": "Choose Unclassified, Yes or No."},
        help_text="For interpretations only. Yes counts the case as unsatisfactory in annual "
        "statistics. No excludes it from that count. Unclassified leaves the status unknown.",
    )

    groups = (
        (
            "Gynecologic choice",
            (
                ("kind", "col-md-4"),
                ("code", "col-md-4"),
                ("position", "col-md-4"),
                ("wording", "col-12"),
            ),
        ),
        (
            "Interpretation settings",
            (
                ("is_negative", "col-12"),
                ("allow_release", "col-12"),
                ("requires_correlation", "col-12"),
                ("is_unsatisfactory", "col-12"),
            ),
        ),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = GynecologyChoice
        fields = [
            "kind",
            "code",
            "position",
            "wording",
            "is_negative",
            "allow_release",
            "requires_correlation",
            "is_unsatisfactory",
        ]
        field_classes = {"code": CodeField}
        labels = {"kind": "List"}
        help_texts = {
            "kind": "Adequacy is selected for each part. Interpretation is selected for the case.",
            "is_negative": "For interpretations only. Mark this when the laboratory classifies "
            "the interpretation as negative.",
            "allow_release": "For negative interpretations only. The cytotechnologist also "
            "needs personal release authority.",
            "requires_correlation": "Mark only interpretations the laboratory classifies as "
            "high-grade or malignant. The issued interpretation determines whether the case "
            "opens review. Later catalog edits leave earlier releases unchanged.",
        }

    def clean(self):
        data = super().clean()
        kind = data.get("kind", self.instance.kind)
        negative = data.get("is_negative")
        release = data.get("allow_release")
        correlation = data.get("requires_correlation")
        unsatisfactory = data.get("is_unsatisfactory")
        if kind == GynecologyKind.ADEQUACY:
            if negative:
                self.add_error("is_negative", "Only an interpretation can be marked negative.")
            if release:
                self.add_error("allow_release", "Only an interpretation can allow release.")
            if correlation:
                self.add_error(
                    "requires_correlation",
                    "Only an interpretation can be marked high-grade or malignant.",
                )
            if unsatisfactory is not None:
                self.add_error(
                    "is_unsatisfactory", "Leave Unsatisfactory set to Unclassified for adequacy."
                )
            return data
        if correlation and (negative or release):
            self.add_error(
                "requires_correlation",
                "Clear Negative and Allow cytotechnologist release to mark this interpretation "
                "high-grade or malignant.",
            )
        elif release and not negative:
            self.add_error("allow_release", "Mark the interpretation Negative to allow release.")
        if unsatisfactory and (negative or release or correlation):
            self.add_error(
                "is_unsatisfactory",
                "To choose Yes for Unsatisfactory, clear Negative, Allow cytotechnologist "
                "release and High-grade or malignant.",
            )
        return data


class GynecologyChoiceEditForm(GynecologyChoiceForm):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = _reason_field()
    reason.help_text = f"{REASON_HELP} Leave out patient details."
    reason.widget.attrs["autocomplete"] = "off"

    class Meta(GynecologyChoiceForm.Meta):
        fields = [
            "position",
            "wording",
            "is_negative",
            "allow_release",
            "requires_correlation",
            "is_unsatisfactory",
            "is_active",
        ]
        help_texts = {
            **GynecologyChoiceForm.Meta.help_texts,
            "is_active": _retire_help("choice"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.kind == GynecologyKind.ADEQUACY:
            del (
                self.fields["is_negative"],
                self.fields["allow_release"],
                self.fields["requires_correlation"],
                self.fields["is_unsatisfactory"],
            )
        elif self.instance.is_unsatisfactory is not None:
            value = "yes" if self.instance.is_unsatisfactory else "no"
            self.initial["is_unsatisfactory"] = value
            # A form from before the upgrade omits the control. Only an explicit
            # selection of Unclassified clears an existing Yes or No.
            key = self.add_prefix("is_unsatisfactory")
            if self.is_bound and key not in self.data:
                self.data = self.data.copy()
                self.data[key] = value


class GynecologyAuthorityForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    reason = _reason_field()
    reason.help_text = f"{REASON_HELP} Leave out patient details."
    reason.widget.attrs["autocomplete"] = "off"
