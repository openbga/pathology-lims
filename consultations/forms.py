"""Staff forms for recording outside consultation evidence."""

import json
from functools import cached_property

from django import forms
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import OuterRef, Subquery
from django.utils.crypto import constant_time_compare, salted_hmac

from cases import corrections
from cases.forms import ClinicianChoiceField, PartForm, StartForm, _reason_field
from cases.models import NARRATIVE_HELP, designator_for
from catalog.models import CaseKind, StainRevision
from catalog.selectors import offered_fixatives, offered_procedures
from clients.models import ClientSite, Clinician
from core.forms import StyledForm
from core.ids import whole_number
from custody.models import LocationRevision
from requisitions.forms import IntakeForm

from . import intake, selectors
from .models import DIAGNOSIS_LIMIT, PROTECTED_FIELDS, ReceiptKind

# Each group must have an item. Bound the two grids together within Django's request field limit.
MAX_GROUPS = 400
MAX_ITEMS = 400
ITEMS_PREFIX = "outside-item"
GROUPS_PREFIX = "outside-group"
REVIEW_SALT = "consultations.reviewed_receipt"


class ReferringStartForm(StartForm):
    """Use a native list of the eligible referring laboratories when scripting is off."""

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["client"]
        field.widget = forms.Select(attrs={"class": "form-select"})
        field.queryset = selectors.referring_clients(user).order_by("name", "pk")
        field.label = "Referring laboratory"
        field.help_text = "Choose the laboratory that sent the outside material."


def diagnosis_field():
    return forms.CharField(
        label="Outside diagnosis as supplied",
        max_length=DIAGNOSIS_LIMIT,
        strip=False,
        widget=forms.Textarea(attrs={"rows": 4, "autocomplete": "off", "spellcheck": "false"}),
        help_text=NARRATIVE_HELP,
    )


def reference_field():
    return forms.CharField(
        label="Outside case number",
        max_length=60,
        strip=False,
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
        help_text="Enter the referring laboratory's case number exactly as supplied.",
    )


def party_fields(form, user, client_id):
    site = form.fields["site"]
    site.queryset = ClientSite.objects.filter(
        client_id=client_id, client__is_active=True, is_active=True
    ).order_by("name", "pk")
    site_id = whole_number(form["site"].value())
    clinician = form.fields["ordering_clinician"]
    clinician.queryset = selectors.referring_clinicians(user, client_id, site_id)


class PartyForm(forms.Form):
    site = forms.ModelChoiceField(
        queryset=ClientSite.objects.none(),
        required=False,
        empty_label="No site named",
        help_text="After changing the site, select Show referring pathologists.",
    )
    ordering_clinician = ClinicianChoiceField(
        queryset=Clinician.objects.none(),
        label="Referring pathologist",
        help_text="Choose an active clinician linked to this referring laboratory and site.",
    )
    party_shown = forms.CharField(required=False, widget=forms.HiddenInput, max_length=2048)

    def clean_submitter_reference(self):
        try:
            return intake.outside_number(self.cleaned_data["submitter_reference"])
        except ValidationError as exc:
            raise ValidationError(exc.messages) from None

    def clean_diagnosis(self):
        try:
            return intake.diagnosis_text(self.cleaned_data["diagnosis"])
        except ValidationError as exc:
            raise ValidationError(exc.messages) from None

    def party_token(self, user, client_id):
        site = self.cleaned_data["site"]
        clinician = self.cleaned_data["ordering_clinician"]
        return selectors.party_evidence(user, client_id, site.pk if site else None, clinician.pk)


class ConsultationCaseForm(PartyForm, IntakeForm):
    patient_information_fields = (*IntakeForm.patient_information_fields, "diagnosis")
    submitter_reference = reference_field()
    diagnosis = diagnosis_field()
    location_revision = forms.ModelChoiceField(
        queryset=LocationRevision.objects.none(),
        label="Initial location",
        help_text="Choose the location inside the laboratory where the received items were placed.",
    )
    receipt_shown = forms.CharField(required=False, widget=forms.HiddenInput, max_length=255)
    confirm_receipt = forms.BooleanField(
        required=False, label="I reviewed the referring party, initial location and received items"
    )

    groups = (
        IntakeForm.groups[0],
        ("Referring laboratory", IntakeForm.groups[1][1][:3] + (("diagnosis", "col-12"),)),
        ("Requisition", IntakeForm.groups[1][1][3:]),
        ("Receipt", IntakeForm.groups[2][1] + (("location_revision", "col-md-6"),)),
    )

    def __init__(self, *args, user, client, **kwargs):
        super().__init__(*args, client=client, **kwargs)
        party_fields(self, user, client.pk)
        self.fields["location_revision"].queryset = selectors.intake_locations(user)
        self.is_referring = selectors.referring_clients(user).filter(pk=client.pk).exists()

    def clean(self):
        data = super().clean()
        if not self.is_referring:
            self.add_error(None, "Choose an active referring laboratory for this case type.")
        case_type = data.get("case_type")
        if case_type and case_type.kind != CaseKind.CONSULTATION:
            self.add_error("case_type", intake.WRONG_KIND)
        return data


class ChangedChoiceSelect(forms.Select):
    """Keep an unavailable selection visible without redisplaying its submitted value."""

    def __init__(self, attrs=None, *, changed_label="Selection changed, reselect or clear"):
        super().__init__(attrs)
        self.changed_label = changed_label

    def optgroups(self, name, value, attrs=None):
        groups = super().optgroups(name, value, attrs)
        if any(value) and not any(
            option["selected"] for _, options, _ in groups for option in options
        ):
            index = len(groups)
            option = self.create_option(name, "selection-changed", self.changed_label, True, index)
            groups.append((None, [option], index))
        return groups


class GroupForm(PartForm):
    def __init__(self, *args, catalog_choices, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["site_text"].required = False
        for name in ("container_label", "containers"):
            del self.fields[name]
        for name, choices in catalog_choices.items():
            attrs = self.fields[name].widget.attrs
            self.fields[name] = forms.TypedChoiceField(
                choices=choices,
                coerce=int,
                empty_value=None,
                required=False,
                widget=ChangedChoiceSelect(attrs),
                error_messages={
                    "invalid_choice": "Reselect a current option or clear the selection."
                },
            )

    def row(self):
        data = self.cleaned_data
        return {
            "container_label": "",
            "site_text": data.get("site_text", ""),
            "laterality": data.get("laterality", ""),
            "procedure": data.get("procedure"),
            "fixative": data.get("fixative"),
            "containers": None,
            "pieces": data.get("pieces"),
            "removed_at": data.get("removed_at"),
            "fixed_at": data.get("fixed_at"),
        }


class BaseGroups(forms.BaseFormSet):
    @cached_property
    def catalog_choices(self):
        return {
            "procedure": [("", "---------"), *((row.pk, str(row)) for row in offered_procedures())],
            "fixative": [("", "---------"), *((row.pk, str(row)) for row in offered_fixatives())],
        }

    def get_form_kwargs(self, index):
        return {"catalog_choices": self.catalog_choices}


Groups = forms.formset_factory(
    GroupForm,
    formset=BaseGroups,
    extra=0,
    min_num=1,
    max_num=MAX_GROUPS,
    validate_max=True,
    absolute_max=MAX_GROUPS,
)


class WordingForm(StyledForm, forms.Form):
    patient_information_fields = PROTECTED_FIELDS
    designation = forms.CharField(
        label="Outside part designation",
        required=False,
        max_length=120,
        strip=False,
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    marking = forms.CharField(
        label="Received marking",
        required=False,
        max_length=120,
        strip=False,
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    unmarked = forms.BooleanField(required=False, label="No marking was present")
    description = forms.CharField(
        label="Outside item description",
        required=False,
        max_length=1000,
        strip=False,
        widget=forms.Textarea(attrs={"rows": 2, "autocomplete": "off", "spellcheck": "false"}),
    )

    def wording(self):
        return {name: self.cleaned_data[name] for name in (*PROTECTED_FIELDS, "unmarked")}


class ItemForm(WordingForm):
    part_sequence = forms.TypedChoiceField(coerce=int, label="Group")
    kind = forms.ChoiceField(
        label="Item kind", choices=[("", "Choose an item kind"), *ReceiptKind.choices]
    )
    parent_key = forms.ChoiceField(
        label="Received parent block",
        required=False,
        help_text="For a slide linked to a received block in the same group. "
        "Leave blank for an independent slide.",
    )
    stain_revision = forms.TypedChoiceField(
        coerce=int,
        empty_value=None,
        required=False,
        label="Requested local stain",
        widget=ChangedChoiceSelect(changed_label="Request changed, reselect or clear"),
        error_messages={
            "invalid_choice": "The request changed. Reselect a stain or clear the request."
        },
        help_text="Only for a slide with an explicit local request.",
    )
    field_order = ("part_sequence", "kind", "parent_key", "stain_revision")

    def __init__(self, *args, group_count, items, key, stains, **kwargs):
        super().__init__(*args, **kwargs)
        self.key = str(key)
        self.fields["part_sequence"].choices = [
            ("", "Choose a group"),
            *((index, f"Group {designator_for(index)}") for index in range(1, group_count + 1)),
        ]
        self.fields["parent_key"].choices = [
            ("", "No parent block"),
            *((str(index), f"Item {index}") for index in range(1, items + 1) if index != key),
        ]
        self.stains = stains
        self.fields["stain_revision"].choices = [
            ("", "No local request"),
            *((pk, f"{row.stain.name} ({row.stain.code})") for pk, row in stains.items()),
        ]

    def _clean_fields(self):
        # The formset ignores deleted rows, but the template still renders each row's fields.
        if "DELETE" in self.fields and self["DELETE"].data:
            self.cleaned_data["DELETE"] = True
        else:
            super()._clean_fields()

    def row(self):
        data = self.cleaned_data
        return {
            "key": self.key,
            "part_sequence": data["part_sequence"],
            "kind": data["kind"],
            "parent_key": data["parent_key"],
            "stain_revision": data["stain_revision"],
            **self.wording(),
        }


class BaseItems(forms.BaseFormSet):
    default_error_messages = {"too_few_forms": "Keep at least one received item."}
    deletion_widget = forms.CheckboxInput(attrs={"class": "form-check-input"})

    def add_fields(self, form, index):
        super().add_fields(form, index)
        form.fields["DELETE"].label = "Remove this item"
        # An added item is part of the roster until the operator removes it.
        form.empty_permitted = False

    def __init__(self, *args, group_count, **kwargs):
        self.group_count = group_count
        super().__init__(*args, **kwargs)

    @cached_property
    def stains(self):
        latest = StainRevision.objects.filter(stain_id=OuterRef("stain_id")).order_by("-sequence")
        return {
            row.pk: row
            for row in StainRevision.objects.filter(
                stain__is_active=True, pk=Subquery(latest.values("pk")[:1])
            )
            .select_related("stain")
            .order_by("stain__name", "pk")
        }

    def get_form_kwargs(self, index):
        return {
            "group_count": self.group_count,
            "items": self.total_form_count(),
            "key": index + 1 if index is not None else 0,
            "stains": self.stains,
        }


Items = forms.formset_factory(
    ItemForm,
    formset=BaseItems,
    extra=0,
    min_num=1,
    max_num=MAX_ITEMS,
    validate_max=True,
    absolute_max=MAX_ITEMS,
    can_delete=True,
    validate_min=True,
)


def receipt_digest(user, form, intake_values, group_values):
    content = [
        user.pk,
        str(form.cleaned_data["submission_id"]),
        form.cleaned_data["case_type"].pk,
        form.patient_choice(),
        form.cleaned_data["submitter_reference"],
        form.cleaned_data["site"].pk if form.cleaned_data["site"] else None,
        form.cleaned_data["ordering_clinician"].pk,
        form.cleaned_data["received_at"],
        form.cleaned_data["received_by"].pk,
        intake_values,
        group_values,
    ]
    payload = json.dumps(content, cls=DjangoJSONEncoder, sort_keys=True)
    return salted_hmac(REVIEW_SALT, payload, algorithm="sha256").hexdigest()


def receipt_matches(user, form, intake_values, group_values):
    try:
        shown = signing.loads(
            form.cleaned_data["receipt_shown"],
            salt=REVIEW_SALT,
            max_age=corrections.EVIDENCE_MAX_AGE,
        )
    except signing.BadSignature:
        return False
    return isinstance(shown, str) and constant_time_compare(
        receipt_digest(user, form, intake_values, group_values), shown
    )


def sign_receipt(user, form, intake_values, group_values):
    return signing.dumps(receipt_digest(user, form, intake_values, group_values), salt=REVIEW_SALT)


class SourceCorrectionForm(StyledForm, PartyForm):
    patient_information_fields = ("diagnosis",)
    submitter_reference = reference_field()
    diagnosis = diagnosis_field()
    reason = _reason_field("Reason for the correction")
    shown = forms.CharField(widget=forms.HiddenInput, max_length=255)

    def __init__(self, *args, user, client_id, **kwargs):
        super().__init__(*args, **kwargs)
        party_fields(self, user, client_id)


class ReceiptCorrectionForm(WordingForm):
    reason = _reason_field("Reason for the correction")
    shown = forms.CharField(widget=forms.HiddenInput, max_length=255)
