"""Fields for the staff referral laboratory register."""

from django import forms
from django.core import signing
from django.utils.text import normalize_newlines

from catalog.forms import CodeField
from catalog.models import code_format
from core.forms import REASON_HELP, GroupedForm, StyledForm

from .models import Laboratory

EVIDENCE_SALT = "referrals.laboratory-edit"
CODE = Laboratory._meta.get_field("code")
NAME = Laboratory._meta.get_field("name")
ADDRESS = Laboratory._meta.get_field("address")


class MultilineField(forms.CharField):
    def to_python(self, value):
        return normalize_newlines(super().to_python(value))


class LaboratoryFields(GroupedForm, StyledForm, forms.Form):
    name = forms.CharField(max_length=NAME.max_length)
    address = MultilineField(
        max_length=ADDRESS.max_length,
        help_text=ADDRESS.help_text,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    groups = (
        (
            "Referral laboratory",
            (("name", "col-md-8"), ("code", "col-md-4"), ("address", "col-12")),
        ),
        ("Location", (("location_revision_id", "col-12"),)),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )


class LaboratoryForm(LaboratoryFields):
    code = CodeField(
        max_length=CODE.max_length,
        validators=[code_format],
        help_text=f"{CODE.help_text} The code is permanent.",
    )
    location_revision_id = forms.TypedChoiceField(
        label="Outside location",
        coerce=int,
        help_text="This location is linked permanently to the referral laboratory.",
    )

    def show_locations(self, locations):
        self.fields["location_revision_id"].choices = [
            ("", "Choose an outside location"),
            *((place.pk, f"{place} · revision {place.revision}") for place in locations),
        ]


class LaboratoryEditForm(LaboratoryFields):
    evidence = forms.CharField(widget=forms.HiddenInput)
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Clear to retire the referral laboratory. Select to restore a retired entry.",
    )
    reason = MultilineField(
        label="Reason for change",
        max_length=1000,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, laboratory, retirement_only, **kwargs):
        super().__init__(
            *args,
            initial={
                "name": laboratory.name,
                "address": laboratory.address,
                "is_active": laboratory.is_active,
                "evidence": signing.dumps(self.revision_of(laboratory), salt=EVIDENCE_SALT),
            },
            **kwargs,
        )
        if retirement_only:
            for key in ("name", "address", "is_active"):
                self.fields.pop(key)

    @staticmethod
    def revision_of(laboratory):
        return [laboratory.pk, laboratory.revision, laboratory.current_location_revision_id]

    def clean_evidence(self):
        try:
            return signing.loads(self.cleaned_data["evidence"], salt=EVIDENCE_SALT)
        except signing.BadSignature as exc:
            raise forms.ValidationError("Reload the form to review the current details.") from exc
