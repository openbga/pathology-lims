"""Forms of the reference list pages. Each kind has a create form (with its code) and an edit form
(without it: a code never changes, so the record page shows it instead), plus a reason and the
revision the page was drawn from."""

from django import forms

from core.forms import REASON_HELP, ActiveFilter, GroupedForm, StyledForm
from reports.models import AmendmentCategory
from requisitions.models import DeficiencyReason

from .models import CaseKind, CaseType, Fixative, Priority, Procedure, SexValue, Stain, StainKind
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


class CaseTypeEditForm(CaseTypeForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(CaseTypeForm.Meta):
        fields = ["name", "kind", "prefix", "is_active"]
        help_texts = {"is_active": _retire_help("case type")}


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
        ("Default", (("is_default", "col-12"),)),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = Stain
        fields = ["name", "code", "kind", "needs_control", "note", "is_default"]
        field_classes = {"code": CodeField}
        widgets = {"note": forms.Textarea(attrs={"rows": 3})}


class StainEditForm(StainForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(StainForm.Meta):
        fields = ["name", "kind", "needs_control", "note", "is_default", "is_active"]
        help_texts = {
            "is_default": "Ordered on a new block unless someone picks another. Marking this "
            "stain moves the mark here; to move it away, mark another stain.",
            "is_active": _retire_help("stain") + " The default stain cannot be retired.",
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
