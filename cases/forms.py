"""Forms of the case pages: choosing the client organization, the accessioning form (the case's
details, its patient and its parts), attaching files, and the list's filters.

The patient is chosen by patient number or an identifier's exact value, or recorded on the same
form. What a person types to find or record a patient is patient information: those fields are
`patient_information_fields`, never kept as typing (accounts.kept), and the views that take them
hide them from error reports (sensitive_post_parameters).
"""

import datetime
import uuid
from copy import copy
from functools import cached_property

from django import forms
from django.core import signing
from django.forms.utils import ErrorDict, ErrorList
from django.utils import timezone

from catalog.models import CaseKind
from catalog.selectors import (
    default_priority,
    offered_case_types,
    offered_fixatives,
    offered_priorities,
    offered_procedures,
    offered_sex_values,
    offered_specimen_types,
    unknown_sex_value,
)
from clients.models import Client, ClientSite, Clinician
from core.forms import GroupedForm, SearchFilter, StaffChoiceField, StyledForm
from core.lookups import RemoteSelect, role_holders
from cytology.gynecology import PREPARATION_CHOICES
from cytology.gynecology import TEXT_FIELDS as GYNECOLOGY_FIELDS
from cytology.gynecology_forms import GynecologicAnswers
from external_systems.forms import offer_systems, patient_identifier_system
from patients.selectors import offered_schemes

from . import status
from .days import laboratory_zone, wall_time
from .lookups import clinicians_for, sites_for
from .models import MAX_PARTS, NARRATIVE_HELP, Case, Laterality, Part, ReceivedVia
from .services import GYNECOLOGY_ONLY, GYNECOLOGY_ROUTE_CHANGED
from .turnaround import STATES as DUE_STATES
from .uploads import RequisitionFiles

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
DATETIME = forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M")
DATETIME_FORMATS = ["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"]
MAX_FORM_PARTS = MAX_PARTS
GYNECOLOGY_TYPES_SALT = "cases.accession.gynecology_types"


def quiet(form):
    """A bound form drawn again without its checks (a patient found, a row added): what was typed,
    no messages yet."""
    form._errors = ErrorDict()
    form.cleaned_data = {}
    return form


def quiet_formset(formset):
    formset._errors = [ErrorDict() for _form in formset.forms]
    formset._non_form_errors = ErrorList()
    for form in formset.forms:
        quiet(form)
    return formset


# --- Times in the laboratory's zone -------------------------------------------------------------


def _instant(text):
    """An aware instant written in ISO 8601, or None."""
    try:
        moment = datetime.datetime.fromisoformat(str(text or ""))
        return timezone.localtime(moment, laboratory_zone()) if timezone.is_aware(moment) else None
    except OverflowError, ValueError:
        return None


class LabTimeField(forms.DateTimeField):
    """A date and time typed to the minute in the laboratory's time zone. A time left as the form
    drew it (`stored`: the default the form showed) gives back that instant exactly, its seconds
    and which of two repeated clock hours it is. A typed time that names a repeated hour (when
    clocks turn back) takes the earlier occurrence, the one that came first; a time that does not
    exist (the hour skipped when clocks go forward) is refused."""

    widget = DATETIME
    stored = None

    def __init__(self, **kwargs):
        kwargs.setdefault("input_formats", DATETIME_FORMATS)
        super().__init__(**kwargs)

    def to_python(self, value):
        if self.stored is not None and isinstance(value, str):
            local = timezone.localtime(self.stored, laboratory_zone())
            shown = local.strftime("%Y-%m-%dT%H:%M")
            if value.strip() in (shown, f"{shown}:{local:%S}"):
                return self.stored
        if value in self.empty_values:
            return None
        if isinstance(value, datetime.datetime):
            return value
        naive = None
        for format in self.input_formats:
            try:
                naive = datetime.datetime.strptime(str(value).strip(), format)
                break
            except ValueError, TypeError:
                continue
        if naive is None:
            raise forms.ValidationError(self.error_messages["invalid"], code="invalid")
        try:
            return wall_time(naive)
        except OverflowError as exc:
            raise forms.ValidationError(self.error_messages["invalid"], code="invalid") from exc
        except ValueError as exc:
            raise forms.ValidationError(str(exc), code="invalid") from exc


def _now_shown():
    """Now in the laboratory's zone, to the minute: the default a receipt time shows."""
    return timezone.localtime(timezone.now(), laboratory_zone()).replace(second=0, microsecond=0)


# --- Step 1: the organization -------------------------------------------------------------------


class StartForm(StyledForm, forms.Form):
    """The first step of accessioning: whose case it is. The next step offers that organization's
    sites and clinicians.

    `any_status`: read the organization whatever its status, for the second step's post, so that
    one deactivated meanwhile is refused there with everything typed kept."""

    client = forms.ModelChoiceField(
        queryset=Client.objects.filter(is_active=True),
        widget=RemoteSelect("active-clients"),
        label="Client organization",
        help_text="The organization that sent the specimens. Its sites and clinicians are "
        "offered next.",
    )

    def __init__(self, *args, any_status=False, **kwargs):
        super().__init__(*args, **kwargs)
        if any_status:
            self.fields["client"].queryset = Client.objects.all()


# --- Step 2: the case ---------------------------------------------------------------------------


class ClinicianChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, clinician):
        return clinician.sort_name


class CaseForm(GroupedForm, StyledForm, GynecologicAnswers):
    """The case's details as the requisition and the receipt give them, and its patient: one
    found by patient number or an identifier's exact value (`found`: the choices the page offers,
    (id, label) pairs), or a new one recorded with the case."""

    # What a person types to find or record a patient: never kept as typing (accounts.kept).
    patient_information_fields = (
        "patient_lookup",
        "family_name",
        "given_names",
        "birth_date",
        "identifier_issuer",
        "identifier_value",
        *GYNECOLOGY_FIELDS,
    )
    PATIENT_FIELDS = (
        "patient_mode",
        "patient_lookup",
        "patient",
        "family_name",
        "given_names",
        "birth_date",
        "sex",
        "identifier_scheme",
        "identifier_issuer",
        "identifier_system",
        "identifier_value",
        "confirm_duplicates",
        "confirm_duplicates_offered",
    )

    groups = (
        (
            "Case",
            (
                ("case_type", "col-md-6"),
                ("priority", "col-md-6"),
            ),
        ),
        (
            "Requisition",
            (
                ("site", "col-md-6"),
                ("ordering_clinician", "col-md-6"),
                ("submitter_reference", "col-md-6"),
                ("requisition_codes", "col-md-6"),
                ("collected_on", "col-md-6"),
                ("collected_time", "col-md-6"),
                ("clinical_history", "col-12"),
                ("clinical_diagnosis", "col-12"),
            ),
        ),
        (
            "Receipt",
            (
                ("received_at", "col-md-6"),
                ("received_via", "col-md-6"),
                ("received_by", "col-md-6"),
            ),
        ),
    )

    submission_id = forms.UUIDField(widget=forms.HiddenInput)
    case_type = forms.ModelChoiceField(
        queryset=offered_case_types(),
        label="Case type",
        help_text="Its prefix starts the case number, which is given when the case is saved.",
    )
    gynecology_types_shown = forms.CharField(required=False, widget=forms.HiddenInput)
    priority = forms.ModelChoiceField(queryset=offered_priorities())
    site = forms.ModelChoiceField(
        queryset=ClientSite.objects.none(), required=False, widget=RemoteSelect("case-sites")
    )
    ordering_clinician = ClinicianChoiceField(
        queryset=Clinician.objects.none(),
        widget=RemoteSelect("case-clinicians"),
        required=False,
        label="Ordering clinician",
        help_text="One of the organization's clinicians. Leave blank when the requisition names "
        "none.",
    )
    submitter_reference = forms.CharField(
        label="Submitter's reference",
        required=False,
        max_length=60,
        help_text="The client's own number for this request, as written on the requisition.",
    )
    requisition_codes = forms.CharField(
        label="Diagnosis codes on the requisition",
        required=False,
        max_length=400,
        help_text="As written on the requisition. They are not checked against any code set.",
    )
    collected_on = forms.DateField(label="Collection date", widget=DATE)
    collected_time = forms.TimeField(
        label="Collection time",
        required=False,
        input_formats=["%H:%M", "%H:%M:%S"],
        widget=forms.TextInput(
            attrs={"inputmode": "numeric", "placeholder": "HH:MM", "autocomplete": "off"}
        ),
        help_text="Where the requisition gives it, in the laboratory's time (24-hour HH:MM).",
    )
    clinical_history = forms.CharField(
        label="Clinical history",
        required=False,
        max_length=4000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=Case._meta.get_field("clinical_history").help_text,
    )
    clinical_diagnosis = forms.CharField(
        label="Clinical diagnosis",
        required=False,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=Case._meta.get_field("clinical_diagnosis").help_text,
    )
    received_at = LabTimeField(
        label="Received",
        help_text="When the specimens reached the laboratory, in the laboratory's time.",
    )
    received_shown = forms.CharField(widget=forms.HiddenInput, required=False)
    received_by = StaffChoiceField(
        queryset=role_holders(),
        widget=RemoteSelect("role-holders"),
        label="Received by",
        empty_label=None,
        help_text="The person who took the specimens in.",
    )
    received_via = forms.ChoiceField(
        label="Arrived by", choices=[("", "Choose how the specimens arrived"), *ReceivedVia.choices]
    )
    files = RequisitionFiles(
        label="Requisition scan",
        help_text="The scanned requisition and any other papers that came with the specimens. "
        "Name the file without the patient's name: the case number is enough.",
    )

    # The patient: found by number or exact identifier, or recorded with the case.
    patient_mode = forms.ChoiceField(
        label="Patient",
        choices=(("existing", "Find a recorded patient"), ("new", "Record a new patient")),
        initial="existing",
        widget=forms.RadioSelect,
    )
    patient_lookup = forms.CharField(
        label="Patient number or identifier",
        required=False,
        max_length=60,
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
        help_text="A patient number (PT-000123) or the exact value of an identifier, such as a "
        "medical record number. Then choose Find.",
    )
    patient = forms.ChoiceField(
        label="Found patients",
        required=False,
        widget=forms.RadioSelect,
    )
    family_name = forms.CharField(label="Family name", required=False, max_length=80)
    given_names = forms.CharField(label="Given names", required=False, max_length=120)
    birth_date = forms.DateField(label="Date of birth", required=False, widget=DATE)
    sex = forms.ModelChoiceField(
        queryset=offered_sex_values(),
        required=False,
        label="Sex",
        help_text="Use the value that means unknown when it is not known or not stated.",
    )
    identifier_scheme = forms.ModelChoiceField(
        queryset=offered_schemes(),
        required=False,
        label="Identifier scheme",
        empty_label="No identifier",
    )
    identifier_issuer = forms.CharField(
        label="Issuer",
        required=False,
        max_length=120,
        help_text="Who gave the identifier, such as the hospital whose record number it is.",
    )
    identifier_system = patient_identifier_system()
    identifier_value = forms.CharField(
        label="Identifier",
        required=False,
        max_length=60,
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    confirm_duplicates = forms.BooleanField(
        required=False, label="This is a different patient: record it anyway"
    )
    confirm_duplicates_offered = forms.CharField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args, client, found=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.client = client
        self.fields["patient"].choices = list(found)
        self.fields["sex"].queryset = offered_sex_values()
        self.fields["identifier_scheme"].queryset = offered_schemes()
        offer_systems(self, "identifier_system")
        if not self.is_bound:
            unknown = unknown_sex_value()
            self.fields["sex"].initial = unknown.pk if unknown else None
        self.fields["case_type"].queryset = offered_case_types()
        self.fields["priority"].queryset = offered_priorities()
        site = self.fields["site"]
        site.queryset = sites_for(client.pk)
        site.widget.lookup_query = {"client": client.pk}
        site.empty_label = "No site named"
        clinician = self.fields["ordering_clinician"]
        clinician.queryset = clinicians_for(client.pk)
        clinician.widget.lookup_query = {"client": client.pk}
        clinician.empty_label = "Not named on the requisition"
        # The default receipt time, as the form drew it: posted back unchanged it keeps its
        # seconds (LabTimeField.stored).
        shown = self.data.get(self.add_prefix("received_shown")) if self.is_bound else None
        self.fields["received_at"].stored = _instant(shown) if shown else None

    @cached_property
    def gynecology_types(self):
        types = self.fields["case_type"].queryset.filter(kind=CaseKind.GYN_CYTOLOGY)
        return [str(pk) for pk in types.values_list("pk", flat=True)]

    gynecology_narrative_help = NARRATIVE_HELP

    @property
    def gynecology_selected(self):
        return str(self["case_type"].value()) in self.gynecology_types

    @property
    def has_gynecology_answers(self):
        return any((field.value() or "").strip() for field in self.gynecology_fields)

    def show_gynecology_choices(self):
        evidence = signing.dumps(self.gynecology_types, salt=GYNECOLOGY_TYPES_SALT)
        if self.is_bound:
            self.data = self.data.copy()
            self.data[self.add_prefix("gynecology_types_shown")] = evidence
        else:
            self.initial["gynecology_types_shown"] = evidence

    def clean(self):
        data = super().clean()
        case_type = data.get("case_type")
        if case_type and (evidence := data.get("gynecology_types_shown")):
            try:
                shown = signing.loads(evidence, salt=GYNECOLOGY_TYPES_SALT)
            except signing.BadSignature:
                self.add_error("case_type", "Review the case type and save again.")
            else:
                if (str(case_type.pk) in shown) != (case_type.kind == CaseKind.GYN_CYTOLOGY):
                    self.add_error("case_type", GYNECOLOGY_ROUTE_CHANGED)
        mode = data.get("patient_mode")
        if mode == "existing":
            if not data.get("patient"):
                self.add_error(
                    "patient_lookup",
                    "Find the patient and choose them, or record a new patient.",
                )
        elif mode == "new":
            if data.get("sex") is None:
                self.add_error("sex", "Choose the patient's sex; use the unknown value if needed.")
            value = (data.get("identifier_value") or "").strip()
            if (value or data.get("identifier_system")) and data.get("identifier_scheme") is None:
                self.add_error("identifier_scheme", "Choose the identifier's scheme.")
            if data.get("identifier_scheme") is not None and not value:
                self.add_error("identifier_value", "Write the identifier, or choose no scheme.")
            if not (data.get("family_name") or "").strip() and not value:
                self.add_error(
                    "family_name",
                    "Give the patient's family name, or an identifier for a patient recorded "
                    "without a name.",
                )
        return data

    def patient_choice(self):
        """The patient arguments of cases.services.accession_case: `patient` (an id) or
        `new_patient` (its details)."""
        data = self.cleaned_data
        if data["patient_mode"] == "existing":
            pk, revision = data["patient"].split(".")
            return {
                "patient": int(pk),
                "expected_patient_revision": int(revision),
                "patient_lookup": data["patient_lookup"],
            }
        identifiers = []
        if data.get("identifier_scheme") is not None:
            identifiers.append(
                (
                    data["identifier_scheme"].pk,
                    data.get("identifier_issuer") or "",
                    data.get("identifier_value") or "",
                    *([system.pk] if (system := data.get("identifier_system")) else []),
                )
            )
        return {
            "new_patient": {
                "family_name": data.get("family_name") or "",
                "given_names": data.get("given_names") or "",
                "birth_date": data.get("birth_date"),
                "sex": data["sex"].pk,
                "identifiers": identifiers,
            }
        }

    def details(self):
        """The case details for cases.services.accession_case."""
        data = self.cleaned_data
        return {
            "priority": data["priority"].pk,
            "site": data["site"].pk if data.get("site") else None,
            "ordering_clinician": (
                data["ordering_clinician"].pk if data.get("ordering_clinician") else None
            ),
            "submitter_reference": data["submitter_reference"],
            "requisition_codes": data["requisition_codes"],
            "collected_on": data["collected_on"],
            "collected_time": data.get("collected_time"),
            "clinical_history": data["clinical_history"],
            "clinical_diagnosis": data["clinical_diagnosis"],
            "received_at": data["received_at"],
            "received_by": data["received_by"].pk,
            "received_via": data["received_via"],
        }


def initial_case(user):
    """The initial values of a new case: the default priority, now, the person accessioning."""
    now = _now_shown()
    priority = default_priority()
    return {
        "priority": priority.pk if priority else None,
        "received_at": now,
        "received_shown": now.isoformat(),
        "submission_id": uuid.uuid4(),
        "received_by": user.pk,
    }


# --- Parts --------------------------------------------------------------------------------------


def _container_label():
    return forms.CharField(
        label="Container label",
        required=False,
        max_length=120,
        help_text=Part._meta.get_field("container_label").help_text,
    )


def _containers():
    return forms.IntegerField(label="Containers", min_value=1, max_value=32767, initial=1)


class PartForm(StyledForm, forms.Form):
    patient_information_fields = ("container_label",)
    # Where an earlier part left empty says so.
    first_field = "site_text"

    container_label = _container_label()
    site_text = forms.CharField(
        label="Site",
        max_length=200,
        help_text=Part._meta.get_field("site_text").help_text,
    )
    laterality = forms.ChoiceField(
        label="Laterality",
        required=False,
        choices=[("", "Not given"), *Laterality.choices],
    )
    procedure = forms.ModelChoiceField(queryset=offered_procedures())
    fixative = forms.ModelChoiceField(queryset=offered_fixatives())
    containers = _containers()
    pieces = forms.IntegerField(label="Pieces", required=False, min_value=1, max_value=32767)
    removed_at = LabTimeField(
        label="Removed from the patient",
        required=False,
        help_text=Part._meta.get_field("removed_at").help_text,
    )
    fixed_at = LabTimeField(
        label="Placed in fixative",
        required=False,
        help_text=Part._meta.get_field("fixed_at").help_text,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["procedure"].queryset = offered_procedures()
        self.fields["fixative"].queryset = offered_fixatives()

    def row(self):
        data = self.cleaned_data
        return {
            "container_label": data["container_label"],
            "site_text": data["site_text"],
            "laterality": data["laterality"],
            "procedure": data["procedure"].pk,
            "fixative": data["fixative"].pk,
            "containers": data["containers"],
            "pieces": data.get("pieces"),
            "removed_at": data.get("removed_at"),
            "fixed_at": data.get("fixed_at"),
        }


class SpecimenForm(StyledForm, forms.Form):
    """A part of a clinical case (cases.services.SPECIMEN_FIELDS)."""

    patient_information_fields = ("container_label",)
    first_field = "specimen_type"

    specimen_type = forms.ModelChoiceField(
        label="Specimen type",
        queryset=offered_specimen_types(),
        help_text="From the specimen types of the laboratory's clinical tests.",
    )
    site_text = forms.CharField(
        label="Site",
        required=False,
        max_length=200,
        help_text="Where the requisition or container gives it, for example left arm.",
    )
    container_label = _container_label()
    containers = _containers()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["specimen_type"].queryset = offered_specimen_types()

    @property
    def specimen_fields(self):
        return self.visible_fields()

    def row(self):
        """The part details as the services take them: the container label only from a form that
        has the field."""
        data = self.cleaned_data
        row = {name: data[name] for name in ("site_text", "containers")}
        row["specimen_type"] = data["specimen_type"].pk
        if "container_label" in self.fields:
            row["container_label"] = data["container_label"]
        return row


class AccessionPartForm(PartForm):
    preparation = forms.ChoiceField(
        label="Preparation",
        choices=[("", "Choose a preparation"), *PREPARATION_CHOICES],
        required=False,
        help_text="Required for each gynecologic part.",
    )

    @property
    def specimen_fields(self):
        return [field for field in self.visible_fields() if field.name != "preparation"]

    @property
    def gynecologic_preparation(self):
        # The gynecologic section shows the requirement. Validation also considers the case
        # type and whether this row is used.
        bound = copy(self["preparation"])
        bound.field = copy(bound.field)
        bound.field.required = True
        return bound


class BaseParts(forms.BaseFormSet):
    def clean(self):
        super().clean()
        later_part = False
        for form in reversed(self.forms):
            if form.has_changed():
                later_part = True
            elif later_part:
                form.add_error(
                    form.first_field, "Complete this part before recording the next letter."
                )
        if not later_part:
            raise forms.ValidationError("Record at least one part.")


Parts = forms.formset_factory(
    AccessionPartForm,
    formset=BaseParts,
    extra=0,
    min_num=1,
    max_num=MAX_FORM_PARTS,
    validate_max=True,
    absolute_max=MAX_FORM_PARTS,
)
Specimens = forms.formset_factory(
    SpecimenForm,
    formset=BaseParts,
    extra=0,
    min_num=1,
    max_num=MAX_FORM_PARTS,
    validate_max=True,
    absolute_max=MAX_FORM_PARTS,
)
PARTS_PREFIX = "part"


def drawn_as_specimens(data):
    """Whether a posted accession form was drawn for a clinical case type."""
    return f"{PARTS_PREFIX}-0-specimen_type" in data


def gynecology_values(form, parts, other):
    """Collect the answers and the preparations for the parts being accessioned."""
    case_type = form.cleaned_data.get("case_type")
    if case_type is None:
        return None
    if case_type.kind != CaseKind.GYN_CYTOLOGY:
        if (
            form.has_gynecology_answers
            or other.has_answers()
            or any(part["preparation"].value() for part in parts)
        ):
            form.add_error("case_type", GYNECOLOGY_ONLY)
        return None
    for part in parts:
        if not part.cleaned_data.get("preparation") and "preparation" not in part.errors:
            part.add_error("preparation", "Choose a preparation for this part.")
    if not other.is_bound or not other.is_valid() or any(part.errors for part in parts):
        other_answers = []
    else:
        other_answers = other.answers()
    return {
        **{name: form.cleaned_data.get(name, "") for name in GYNECOLOGY_FIELDS},
        "other_history": other_answers,
        "preparations": [part.cleaned_data.get("preparation", "") for part in parts],
    }


# --- Files after accessioning -------------------------------------------------------------------


class FilesForm(StyledForm, forms.Form):
    files = RequisitionFiles(
        label="Files",
        required=True,
        help_text="A requisition scan made later, or other papers that came with the specimens. "
        "Name the file without the patient's name.",
    )


# --- The list -----------------------------------------------------------------------------------


class CaseFilter(SearchFilter):
    date_ranges = ("received",)

    status = forms.ChoiceField(required=False, label="Status")
    case_type = forms.ModelChoiceField(
        queryset=offered_case_types(),
        required=False,
        empty_label="Any case type",
        label="Case type",
    )
    client = forms.ModelChoiceField(
        queryset=Client.objects.all(),
        widget=RemoteSelect("clients"),
        required=False,
        empty_label="Any organization",
        label="Client organization",
    )
    priority = forms.ModelChoiceField(
        queryset=offered_priorities(), required=False, empty_label="Any priority"
    )
    received_from = forms.DateField(required=False, label="Received from", widget=DATE)
    received_to = forms.DateField(required=False, label="Received to", widget=DATE)
    files = forms.ChoiceField(
        required=False, choices=[("", "Any"), ("none", "None")], label="Requisition files"
    )
    clinician = forms.ChoiceField(
        required=False, choices=[("", "Any"), ("none", "None")], label="Ordering clinician"
    )
    # Cases with no bill-to party recorded (billing.models.BillingDetails), as Billing's
    # dashboard counts them.
    bill_to = forms.ChoiceField(
        required=False, choices=[("", "Any"), ("none", "None")], label="Bill-to party"
    )
    # Signed-out cases with no charge line that is not voided a laboratory day after sign-out
    # (billing.selectors.signed_cutoff), as Billing's dashboard counts them.
    charge_line = forms.ChoiceField(
        required=False,
        choices=[("", "Any"), ("late", "None a laboratory day after sign-out")],
        label="Charge line",
    )
    # As on the histology queues: the cases whose priority comes before the default priority
    # (catalog.selectors.ahead_of_default), the count a dashboard figure gives beside its own.
    ahead = forms.ChoiceField(
        required=False,
        choices=[("", "Any priority order"), ("yes", "Ahead of the default priority")],
        label="Priority order",
    )

    # Open cases past their due date, or due today (cases.turnaround), as the dashboards count.
    due = forms.ChoiceField(
        required=False,
        choices=[("", "Any due date"), *DUE_STATES],
        label="Due",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["status"].choices = [
            ("", "Any status"),
            (status.OPEN, status.OPEN_LABEL),
            *status.choices(),
        ]
        # Every type and priority, retired ones too: older cases name them.
        from catalog.models import CaseType, Priority

        self.fields["case_type"].queryset = CaseType.objects.order_by("-is_active", "name", "pk")
        self.fields["priority"].queryset = Priority.objects.order_by(
            "-is_active", "position", "name", "pk"
        )


# --- Corrections, cancellation and a move (cases.corrections) -----------------------------------

CORRECTION_REASON_HELP = (
    "Kept with the correction as written. Do not repeat the patient's name or identifiers."
)


def _reason_field(label):
    from .corrections import REASON_LIMIT

    return forms.CharField(
        label=label,
        max_length=REASON_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=CORRECTION_REASON_HELP,
    )


def _revision_field():
    return forms.IntegerField(widget=forms.HiddenInput, min_value=1, max_value=2**31 - 1)


def _shown_field():
    """The evidence of what the page showed (cases.corrections.issue): the record, the person, the
    revisions, the patient the case named and a digest of each value shown, signed and dated. The
    service it is posted to verifies it and compares it under its locks; a page drawn again after
    someone else's change applies only the details the person changed from it."""
    return forms.CharField(widget=forms.HiddenInput, required=False, strip=False)


def _with_current(queryset, model, current_id):
    """`queryset`, plus the record `current_id` the case names now (one retired meanwhile stays
    selectable: the service checks only a record newly chosen)."""
    from django.db.models import Q

    if current_id is None:
        return queryset
    return model.objects.filter(Q(pk__in=queryset.values("pk")) | Q(pk=current_id))


class CaseCorrectionForm(GroupedForm, StyledForm, forms.Form):
    """Correct details: every accessioning detail of a case (cases.services.DETAIL_FIELDS), the
    reason, and the case's revision the form was drawn from. The fields are the accessioning
    form's; the organization's sites and clinicians are offered, with the ones the case names now
    even when they were retired."""

    kept_revision = "expected_revision"
    groups = (
        (
            "Requisition",
            (
                ("site", "col-md-6"),
                ("ordering_clinician", "col-md-6"),
                ("submitter_reference", "col-md-6"),
                ("requisition_codes", "col-md-6"),
                ("collected_on", "col-md-6"),
                ("collected_time", "col-md-6"),
                ("clinical_history", "col-12"),
                ("clinical_diagnosis", "col-12"),
            ),
        ),
        ("Case", (("priority", "col-md-6"),)),
        (
            "Receipt",
            (
                ("received_at", "col-md-6"),
                ("received_via", "col-md-6"),
                ("received_by", "col-md-6"),
            ),
        ),
        ("Correction", (("reason", "col-12"),)),
    )

    site = CaseForm.base_fields["site"]
    ordering_clinician = CaseForm.base_fields["ordering_clinician"]
    submitter_reference = CaseForm.base_fields["submitter_reference"]
    requisition_codes = CaseForm.base_fields["requisition_codes"]
    priority = CaseForm.base_fields["priority"]
    collected_on = CaseForm.base_fields["collected_on"]
    collected_time = CaseForm.base_fields["collected_time"]
    clinical_history = CaseForm.base_fields["clinical_history"]
    clinical_diagnosis = CaseForm.base_fields["clinical_diagnosis"]
    received_at = CaseForm.base_fields["received_at"]
    received_shown = CaseForm.base_fields["received_shown"]
    received_by = CaseForm.base_fields["received_by"]
    received_via = CaseForm.base_fields["received_via"]
    reason = _reason_field("Reason for the correction")
    expected_revision = _revision_field()
    shown = _shown_field()

    def __init__(self, *args, client_id, current, outside=False, **kwargs):
        """`current`: the ids the case names now (site_id, ordering_clinician_id, priority_id,
        received_by_id)."""
        from accounts.models import User

        super().__init__(*args, **kwargs)
        site = self.fields["site"]
        site.queryset = _with_current(sites_for(client_id), ClientSite, current["site_id"])
        site.widget.lookup_query = {"client": client_id}
        site.empty_label = "No site named"
        clinician = self.fields["ordering_clinician"]
        clinician.queryset = _with_current(
            clinicians_for(client_id), Clinician, current["ordering_clinician_id"]
        )
        clinician.widget.lookup_query = {"client": client_id}
        clinician.empty_label = "Not named on the requisition"
        self.fields["priority"].queryset = offered_priorities(current["priority_id"])
        self.fields["received_by"].queryset = _with_current(
            role_holders(), User, current["received_by_id"]
        )
        shown = self.data.get(self.add_prefix("received_shown")) if self.is_bound else None
        if not self.is_bound:
            shown = self.initial.get("received_shown")
        self.fields["received_at"].stored = _instant(shown) if shown else None

        if outside:
            for name in (
                "site",
                "ordering_clinician",
                "submitter_reference",
                "received_at",
                "received_by",
            ):
                self.fields[name].disabled = True
            self.fields["ordering_clinician"].label = "Referring pathologist"
            self.fields["ordering_clinician"].help_text = ""
            self.fields["submitter_reference"].label = "Outside case number"
            self.fields["submitter_reference"].help_text = ""

    def details(self):
        """The case details for cases.corrections.correct_case."""
        data = self.cleaned_data
        return {
            "site": data["site"].pk if data.get("site") else None,
            "ordering_clinician": (
                data["ordering_clinician"].pk if data.get("ordering_clinician") else None
            ),
            "submitter_reference": data["submitter_reference"],
            "priority": data["priority"].pk,
            "collected_on": data["collected_on"],
            "collected_time": data.get("collected_time"),
            "received_at": (
                self.initial["received_at"]
                if self.fields["received_at"].disabled
                else data["received_at"]
            ),
            "received_by": data["received_by"].pk,
            "received_via": data["received_via"],
            "clinical_history": data["clinical_history"],
            "clinical_diagnosis": data["clinical_diagnosis"],
            "requisition_codes": data["requisition_codes"],
        }


def initial_correction(row):
    """The correction form's initial values from the case as read (a dict of its columns)."""
    received = timezone.localtime(row["received_at"], laboratory_zone())
    return {
        "site": row["site_id"],
        "ordering_clinician": row["ordering_clinician_id"],
        "submitter_reference": row["submitter_reference"],
        "priority": row["priority_id"],
        "collected_on": row["collected_on"],
        "collected_time": row["collected_time"],
        "received_at": received,
        "received_shown": received.isoformat(),
        "received_by": row["received_by_id"],
        "received_via": row["received_via"],
        "clinical_history": row["clinical_history"],
        "clinical_diagnosis": row["clinical_diagnosis"],
        "requisition_codes": row["requisition_codes"],
        "expected_revision": row["revision"],
    }


class PartCorrectionForm(PartForm):
    """Correct part: the part's details (cases.services.PART_FIELDS), the reason and the part's
    revision. The container label is patient information: the field is there only for a keeper who
    holds "Can view patient information" (`holder`), and is never kept as typing."""

    kept_revision = "expected_revision"
    removed_shown = forms.CharField(widget=forms.HiddenInput, required=False)
    fixed_shown = forms.CharField(widget=forms.HiddenInput, required=False)
    reason = _reason_field("Reason for the correction")
    expected_revision = _revision_field()
    shown = _shown_field()

    def __init__(self, *args, holder, current, outside=False, grouping=False, **kwargs):
        """`current`: the part's procedure_id and fixative_id now (a retired one stays
        selectable)."""
        super().__init__(*args, **kwargs)
        if not holder or outside:
            del self.fields["container_label"]
        self.fields["procedure"].queryset = offered_procedures(current["procedure_id"])
        self.fields["fixative"].queryset = offered_fixatives(current["fixative_id"])
        for name in ("removed", "fixed"):
            if self.is_bound:
                shown = self.data.get(self.add_prefix(f"{name}_shown"))
            else:
                shown = self.initial.get(f"{name}_shown")
            self.fields[f"{name}_at"].stored = _instant(shown) if shown else None
        if outside:
            for name in ("site_text", "procedure", "fixative"):
                self.fields[name].required = False
            del self.fields["containers"]
        if grouping:
            for name in ("pieces", "removed_at", "fixed_at", "removed_shown", "fixed_shown"):
                del self.fields[name]

    def row(self):
        """The part details for cases.corrections.correct_part: the container label only from a
        holder's form."""
        data = self.cleaned_data
        row = {
            "site_text": data["site_text"],
            "laterality": data["laterality"],
            "procedure": data["procedure"].pk if data.get("procedure") else None,
            "fixative": data["fixative"].pk if data.get("fixative") else None,
        }
        for name in ("container_label", "containers", "pieces", "removed_at", "fixed_at"):
            if name in self.fields:
                row[name] = data.get(name)
        return row


def initial_part(row, label=None):
    """The part form's initial values from the part as read; `label` only for a holder."""
    initial = {
        "site_text": row["site_text"],
        "laterality": row["laterality"],
        "procedure": row["procedure_id"],
        "fixative": row["fixative_id"],
        "containers": row["containers"],
        "pieces": row["pieces"],
        "expected_revision": row["revision"],
    }
    for name in ("removed", "fixed"):
        moment = row[f"{name}_at"]
        if moment is not None:
            local = timezone.localtime(moment, laboratory_zone())
            initial[f"{name}_at"] = local
            initial[f"{name}_shown"] = local.isoformat()
    if label is not None:
        initial["container_label"] = label
    return initial


class SpecimenCorrectionForm(SpecimenForm):
    """Correct part, for a part of a clinical case: as PartCorrectionForm."""

    kept_revision = "expected_revision"
    reason = _reason_field("Reason for the correction")
    expected_revision = _revision_field()
    shown = _shown_field()

    def __init__(self, *args, holder, current, **kwargs):
        """`current`: the part's specimen_type_id now (a retired one stays selectable)."""
        super().__init__(*args, **kwargs)
        if not holder:
            del self.fields["container_label"]
        self.fields["specimen_type"].queryset = offered_specimen_types(current["specimen_type_id"])


def initial_specimen(row, label=None):
    """initial_part for a part of a clinical case."""
    initial = {
        "specimen_type": row["specimen_type_id"],
        "site_text": row["site_text"],
        "containers": row["containers"],
        "expected_revision": row["revision"],
    }
    if label is not None:
        initial["container_label"] = label
    return initial


class CancelForm(StyledForm, forms.Form):
    """Cancel case: the reason, and the evidence of what the page showed (the case's revision and
    the patient it named). A kept draft is given back with the revision it was typed against
    (accounts.kept), so a case changed since is shown for review, never cancelled unseen."""

    kept_revision = "expected_revision"
    reason = _reason_field("Reason for cancelling")
    expected_revision = _revision_field()
    shown = _shown_field()


class MoveFindForm(StyledForm, forms.Form):
    """The move's first step: find the patient the case belongs to, by patient number or an
    identifier's exact value (posted, never in the address, never kept as typing)."""

    patient_information_fields = ("patient_lookup",)

    patient_lookup = CaseForm.base_fields["patient_lookup"]
    patient = forms.ChoiceField(label="Found patients", required=False, widget=forms.RadioSelect)

    def __init__(self, *args, found=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["patient"].choices = list(found)

    def clean(self):
        data = super().clean()
        if not data.get("patient"):
            self.add_error("patient_lookup", "Find the patient and choose them.")
        return data

    def chosen(self):
        """The chosen patient's (id, revision), as the finder offered it."""
        pk, revision = self.cleaned_data["patient"].split(".")
        return int(pk), int(revision)


class MoveForm(StyledForm, forms.Form):
    """The move's second step: the reason, the check, and the evidence of the comparison the page
    showed (the case's revision, the patient it names now and the patient chosen, each at its
    revision)."""

    reason = _reason_field("Reason for the move")
    confirm = forms.BooleanField(label="I checked that this case belongs to this patient")
    shown = _shown_field()
