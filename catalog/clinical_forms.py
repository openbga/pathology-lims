"""Forms of the clinical test pages (catalog.clinical_views). As in catalog.forms, a create form
has the code and an edit form does not, but has a reason and the revision the page was drawn from.
What never changes once saved (a unit's symbol, a result field's type) is on the create form
only."""

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q

from core.forms import GroupedForm, StyledForm

from .clinical_models import (
    ClinicalSection,
    ClinicalTest,
    ReferenceInterval,
    ResultField,
    ResultKind,
    SpecimenType,
    Unit,
)
from .clinical_tests import check_kind, clean_choices
from .forms import CodeField, StatusFilter, _reason_field, _retire_help
from .models import SexValue
from .reference_intervals import check, plain_zero

STATUS = ("Status", (("is_active", "col-12"),))
CHANGE = ("Change record", (("reason", "col-12"),))


class ClinicalSectionForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        ("Clinical section", (("name", "col-md-8"), ("code", "col-md-4"))),
        STATUS,
        CHANGE,
    )

    class Meta:
        model = ClinicalSection
        fields = ["name", "code"]
        field_classes = {"code": CodeField}


class ClinicalSectionEditForm(ClinicalSectionForm):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(ClinicalSectionForm.Meta):
        fields = ["name", "is_active"]
        help_texts = {
            "is_active": "Clear to retire the section. Its tests keep it, and it is no longer "
            "offered for other tests."
        }


class SpecimenTypeForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        (
            "Specimen type",
            (("name", "col-md-8"), ("code", "col-md-4"), ("container", "col-md-8")),
        ),
        STATUS,
        CHANGE,
    )

    class Meta:
        model = SpecimenType
        fields = ["name", "code", "container"]
        field_classes = {"code": CodeField}


class SpecimenTypeEditForm(SpecimenTypeForm):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(SpecimenTypeForm.Meta):
        fields = ["name", "container", "is_active"]
        help_texts = {
            "is_active": "Clear to retire the specimen type. Tests that accept it keep it, and it "
            "is no longer offered for other tests."
        }


class UnitForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        ("Unit", (("name", "col-md-8"), ("code", "col-md-4"), ("symbol", "col-md-4"))),
        STATUS,
        CHANGE,
    )

    class Meta:
        model = Unit
        fields = ["name", "code", "symbol"]
        field_classes = {"code": CodeField}


class UnitEditForm(UnitForm):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(UnitForm.Meta):
        fields = ["name", "is_active"]
        help_texts = {
            "is_active": "Clear to retire the unit. Result fields that use it keep it, and it is "
            "no longer offered for others."
        }


def _offered(model, keep=()):
    """The active records of a list, and any the record being edited names already."""
    return model.objects.filter(Q(is_active=True) | Q(pk__in=keep)).order_by("name", "pk")


class _Named:
    """Say which of the records a test names already is retired."""

    def label_from_instance(self, record):
        return str(record) if record.is_active else f"{record}, retired"


class NamedChoice(_Named, forms.ModelChoiceField):
    pass


class NamedChoices(_Named, forms.ModelMultipleChoiceField):
    pass


class ClinicalTestFilter(StatusFilter):
    section = forms.ModelChoiceField(
        ClinicalSection.objects.order_by("name", "pk"),
        required=False,
        empty_label="Any section",
        label="Section",
    )


class ClinicalTestForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        (
            "Clinical test",
            (
                ("name", "col-md-8"),
                ("code", "col-md-4"),
                ("section", "col-md-8"),
                ("specimen_types", "col-12"),
            ),
        ),
        STATUS,
        CHANGE,
    )

    class Meta:
        model = ClinicalTest
        fields = ["name", "code", "section", "specimen_types"]
        field_classes = {
            "code": CodeField,
            "section": NamedChoice,
            "specimen_types": NamedChoices,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        test = self.instance
        types = test.specimen_types.values_list("pk", flat=True) if test.pk else ()
        self.fields["section"].queryset = _offered(ClinicalSection, [test.section_id])
        self.fields["specimen_types"].queryset = _offered(SpecimenType, types)


class ClinicalTestEditForm(ClinicalTestForm):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(ClinicalTestForm.Meta):
        fields = ["name", "section", "specimen_types", "is_active"]
        help_texts = {"is_active": _retire_help("test")}


class ResultFieldForm(GroupedForm, StyledForm, forms.ModelForm):
    """One result field. The unit and decimal places belong to a number and the choices to a
    choice from a list; static/js/result-field-form.js hides the ones that do not apply."""

    choices = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text="One choice on each line, in the order staff see them.",
    )
    groups = (
        (
            "Result field",
            (
                ("name", "col-md-8"),
                ("code", "col-md-4"),
                ("kind", "col-md-8"),
                ("position", "col-md-4"),
            ),
        ),
        ("Number", (("unit", "col-md-8"), ("decimals", "col-md-4"))),
        ("Choices", (("choices", "col-12"),)),
        STATUS,
        CHANGE,
    )

    class Meta:
        model = ResultField
        fields = ["name", "code", "kind", "position", "unit", "decimals", "choices"]
        field_classes = {"code": CodeField, "unit": NamedChoice}
        help_texts = {"position": "Where it appears in the result; lower comes first."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["unit"].queryset = _offered(Unit, [self.instance.unit_id])
        self.fields["unit"].empty_label = "No unit"
        self.initial["choices"] = "\n".join(self.instance.choices)

    def clean_choices(self):
        """The lines as a list. An empty line is no choice, so it is left out."""
        lines = [line.strip() for line in self.cleaned_data["choices"].splitlines()]
        try:
            return clean_choices([line for line in lines if line])
        except ValidationError as error:
            raise ValidationError(error.message_dict["choices"]) from None

    def clean(self):
        data = super().clean()
        kind = data.get("kind") or self.instance.kind
        if kind:
            details = {name: data.get(name) for name in ("unit", "decimals")}
            try:
                check_kind(ResultField(kind=kind, choices=data.get("choices") or [], **details))
            except ValidationError as error:
                for name, messages in error.message_dict.items():
                    if name not in self.errors:
                        self.add_error(name, messages)
        return data


class ResultFieldEditForm(ResultFieldForm):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = _reason_field()

    class Meta(ResultFieldForm.Meta):
        fields = ["name", "position", "unit", "decimals", "choices", "is_active"]
        help_texts = {
            **ResultFieldForm.Meta.help_texts,
            "is_active": "Clear to retire the field. The next version of the test leaves it out, "
            "and earlier versions keep it.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The type is fixed, so only its own details are asked for.
        if self.instance.kind != ResultKind.NUMERIC:
            del self.fields["unit"], self.fields["decimals"]
        if self.instance.kind != ResultKind.CHOICE:
            del self.fields["choices"]


class ReferenceIntervalForm(GroupedForm, StyledForm, forms.ModelForm):
    """A new interval of one numeric result field, `expected_revision` as the page showed it."""

    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    groups = (
        (
            "Patients",
            (
                ("sex", "col-12"),
                ("age_from", "col-6"),
                ("age_from_unit", "col-6"),
                ("age_under", "col-6"),
                ("age_under_unit", "col-6"),
            ),
        ),
        ("Limits", (("low", "col-6"), ("high", "col-6"), ("source", "col-12"))),
    )

    class Meta:
        model = ReferenceInterval
        fields = [
            "sex",
            "age_from",
            "age_from_unit",
            "age_under",
            "age_under_unit",
            "low",
            "high",
            "source",
        ]
        help_texts = {
            "sex": "Leave empty for every sex.",
            "age_from": "The first age it covers. Leave empty to start at birth.",
            "age_under": "The first age it no longer covers. Leave empty for no end.",
        }
        widgets = {
            **{
                name: forms.NumberInput(attrs={"inputmode": "numeric"})
                for name in ("age_from", "age_under")
            },
            **{name: forms.NumberInput(attrs={"inputmode": "decimal"}) for name in ("low", "high")},
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["sex"].queryset = SexValue.objects.filter(is_active=True, means_unknown=False)
        self.fields["sex"].empty_label = "Every sex"
        for name in ("age_from_unit", "age_under_unit"):
            self.fields[name].choices = [("", "No age"), *self.fields[name].choices[1:]]

    def clean_low(self):
        return plain_zero(self.cleaned_data["low"])

    def clean_high(self):
        return plain_zero(self.cleaned_data["high"])

    def clean(self):
        data = super().clean()
        shown = {name: data.get(name) for name in self._meta.fields if name != "source"}
        try:
            check(ReferenceInterval(**shown))
        except ValidationError as error:
            for name, messages in error.message_dict.items():
                # An unreadable limit is a limit given: nothing is missing beside it.
                if name not in self.errors and not (name == "low" and "high" in self.errors):
                    self.add_error(name, messages)
        return data


class RetireIntervalForm(GroupedForm, StyledForm, forms.Form):
    groups = (CHANGE,)
    reason = _reason_field()
