"""Forms of the patient pages (patients.views).

Every field that holds patient information is rendered with autocomplete off, so a browser does
not offer it again in another form, and no form here keeps typing at a sign-out (none opts in to
accounts.kept). A posted value is never written into an address. A form's errors are their
messages only (MessagesOnly): Django keeps a refused value in a validation error's parameters (a
value too long, say), which nothing that shows or reports the error needs.
"""

from decimal import Decimal

from django import forms
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.forms.utils import ErrorDict
from django.views.decorators.debug import sensitive_variables

from catalog.models import SexValue
from catalog.selectors import offered_sex_values
from core.forms import REASON_HELP, ActiveFilter, GroupedForm, StyledForm
from core.widgets import TelInput
from external_systems.forms import offer_systems, patient_identifier_system

from .ages import OLDEST_YEARS, lab_today, years_before
from .models import IDENTIFIER_MAX, Patient, PatientIdentifier
from .selectors import NAME_MIN, offered_schemes, patient_schemes

IDENTIFIER_HELP = (
    "Exactly as written, apart from spaces before or after it. Compared by its letters and digits "
    "only, so spaces, hyphens and capitals do not matter."
)
DUPLICATE_LABEL = "This is a different patient: save anyway"
DUPLICATE_HELP = "Another active patient holds this identifier under the same scheme."
NARRATIVE_HELP = (
    "Kept in the history as written. Do not repeat the patient's name, date of birth or "
    "identifiers here."
)
PRIVATE = {"autocomplete": "off", "spellcheck": "false"}


@sensitive_variables()
def private(widget):
    """`widget` with the browser's own typing memory turned off."""
    widget.attrs.update(PRIVATE)
    return widget


@sensitive_variables()
def offer_confirmation(form, duplicates):
    """Keep the form's "save anyway" box only once the service has found another active patient
    holding an identifier (`duplicates`), with a hidden field carrying the signed token of what
    the notice showed, so the service can compare what the person confirmed with what holds then."""
    if duplicates:
        form.fields["confirm_duplicates_offered"] = forms.CharField(
            widget=forms.HiddenInput, required=False
        )
    else:
        del form.fields["confirm_duplicates"]


@sensitive_variables()
def messages_only(errors):
    """`errors` (a ValidationError, or what Form.add_error takes) as a ValidationError of the same
    shape whose errors are their messages and codes alone: no parameters, so the value a field
    refused is not carried with it, nor written into the message: only the rule's own numbers (a
    limit, a length measured) are filled in, the input and anything else read WITHHELD
    (_message)."""
    if not isinstance(errors, ValidationError):
        errors = ValidationError(errors)
    if hasattr(errors, "error_dict"):
        return ValidationError({name: _plain(found) for name, found in errors.error_dict.items()})
    return ValidationError(_plain(errors.error_list))


# What a message says in place of a parameter that could be what was typed.
WITHHELD = "the value given"


# A validation message's parameters that state the rule (a limit, a number of digits), filled in
# when they are numbers. Django's validators name the input itself "value"; a value validator's
# "show_value" is that input again, while a length validator's "show_value" (and a file field's
# "length") is how long it is, which the rule speaks of.
RULE_PARAMETERS = frozenset(
    {
        "limit_value",
        "max",
        "min",
        "max_digits",
        "decimal_places",
        "max_whole_digits",
        "offset",
        "num",
    }
)
MEASURES = frozenset({"show_value", "length"})
_ABSENT = object()


@sensitive_variables()
def _number(value):
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


@sensitive_variables()
def _filled(params):
    """`params` as a message may show them: a rule parameter that is a number as it is; a measure
    that is a number and is not the input itself; anything else (the input, a parameter equal to
    it, a name this does not know, any text) WITHHELD."""
    given = params.get("value", _ABSENT)
    shown = {}
    for key, value in params.items():
        known = key in RULE_PARAMETERS or (key in MEASURES and given is not _ABSENT)
        is_input = key == "value" or (given is not _ABSENT and value == given)
        shown[key] = value if known and _number(value) and not is_input else WITHHELD
    return shown


@sensitive_variables()
def _message(error):
    """`error`'s message with only its rule's numbers filled in (_filled): whatever the validator,
    what was typed is never written into it. Positional parameters, which carry no name to tell
    a limit from the input, all read WITHHELD. A message its parameters cannot fill is kept as
    written, placeholders and all."""
    message, params = error.message, error.params  # a lazy plural picks its form on `%`
    if not params:
        return str(message)
    if isinstance(params, dict):
        filled = _filled(params)
    elif isinstance(params, tuple):
        filled = tuple(WITHHELD for _value in params)
    else:
        filled = WITHHELD
    try:
        return str(message % filled)
    except TypeError, ValueError, KeyError:
        return str(message)


@sensitive_variables()
def _plain(errors):
    return [ValidationError(_message(error), code=error.code) for error in errors]


class MessagesOnly:
    """A form whose errors keep their messages and codes, never the values refused (a field's
    "value" parameter, say): what the page shows and an error report holds are the same words."""

    @sensitive_variables()
    def full_clean(self):
        super().full_clean()
        if not getattr(self, "_errors", None):
            return
        quiet = ErrorDict(renderer=self.renderer)
        for name, found in self._errors.items():
            quiet[name] = self.error_class(
                _plain(found.as_data()),
                error_class="nonfield" if name == NON_FIELD_ERRORS else None,
                renderer=self.renderer,
                field_id=getattr(found, "field_id", None),
            )
        self._errors = quiet

    @sensitive_variables()
    def add_error(self, field, error):
        super().add_error(field, messages_only(error))


class SchemeChoiceField(forms.ModelChoiceField):
    @sensitive_variables()
    def label_from_instance(self, scheme):
        return scheme.name if scheme.is_active else f"{scheme.name}, retired"


class SexChoiceField(forms.ModelChoiceField):
    @sensitive_variables()
    def label_from_instance(self, sex):
        return sex.name if sex.is_active else f"{sex.name}, retired"


@sensitive_variables()
def sex_choices(current=None):
    """Active sex values in the laboratory's order, and the patient's `current` one however it
    stands (catalog.selectors)."""
    return offered_sex_values(current)


class PatientDetailsForm(MessagesOnly, GroupedForm, StyledForm, forms.ModelForm):
    """New patient, and Correct details. The age field is for a patient whose date of birth is not
    known: the service records an estimated date from it."""

    age_years = forms.IntegerField(
        required=False,
        min_value=0,
        max_value=OLDEST_YEARS,
        label="Age in years, when the date of birth is not known",
        help_text="Records an estimated date of birth: the same day that many years ago.",
    )

    groups = (
        (
            "Name",
            (
                ("family_name", "col-md-5"),
                ("given_names", "col-md-7"),
                ("other_names", "col-12"),
            ),
        ),
        (
            "Sex and age",
            (
                ("sex", "col-md-4"),
                ("birth_date", "col-md-4"),
                ("age_years", "col-md-4"),
                ("birth_date_estimated", "col-12"),
            ),
        ),
        (
            "Address and phone",
            (
                ("address_line1", "col-12"),
                ("address_line2", "col-12"),
                ("city", "col-md-6"),
                ("region", "col-md-6"),
                ("postal_code", "col-md-4"),
                ("country", "col-md-8"),
                ("phone", "col-md-6"),
            ),
        ),
    )

    class Meta:
        model = Patient
        fields = [
            "family_name",
            "given_names",
            "other_names",
            "sex",
            "birth_date",
            "birth_date_estimated",
            "address_line1",
            "address_line2",
            "city",
            "region",
            "postal_code",
            "country",
            "phone",
        ]
        field_classes = {"sex": SexChoiceField}
        widgets = {
            "family_name": private(forms.TextInput()),
            "given_names": private(forms.TextInput()),
            "other_names": private(forms.TextInput()),
            "birth_date": private(forms.DateInput(attrs={"type": "date"})),
            "address_line1": private(forms.TextInput()),
            "address_line2": private(forms.TextInput()),
            "city": private(forms.TextInput()),
            "region": private(forms.TextInput()),
            "postal_code": private(forms.TextInput()),
            "country": private(forms.TextInput()),
            "phone": private(TelInput()),
        }
        help_texts = {
            "family_name": "Leave blank only for a patient recorded by an identifier alone. The "
            "history records that a name was given or changed, never what it is.",
            "birth_date": "The history records that it was given or changed, never the date.",
        }

    @sensitive_variables()
    def __init__(self, *args, current_sex=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["sex"].queryset = sex_choices(current_sex)
        self.fields["sex"].empty_label = "Choose"
        for name in ("family_name", "given_names", "other_names"):
            self.fields[name].widget.attrs.update(PRIVATE)

    @sensitive_variables()
    def clean(self):
        """An age given without a date records the date that many years ago, estimated: worked
        out here, before the model's own checks see the date (an estimate needs one)."""
        data = super().clean()
        if data.get("age_years") is not None:
            if data.get("birth_date"):
                self.add_error("age_years", "Give the date of birth or the age, not both.")
            else:
                data["birth_date"] = years_before(lab_today(), data["age_years"])
                data["birth_date_estimated"] = True
        return data

    @sensitive_variables()
    def details(self):
        """The details as the service takes them (patients.services.DETAIL_FIELDS)."""
        data = self.cleaned_data
        details = {name: data.get(name) for name in self.Meta.fields}
        details["sex"] = data["sex"].pk
        details["birth_date_estimated"] = bool(data.get("birth_date_estimated"))
        return details


class PatientForm(PatientDetailsForm):
    """New patient: the details and a first identifier. More identifiers are added on the
    patient's page."""

    identifier_scheme = SchemeChoiceField(
        queryset=None,
        required=False,
        empty_label="No identifier yet",
        label="Identifier scheme",
    )
    identifier_issuer = forms.CharField(
        required=False,
        max_length=120,
        label="Issuer",
        help_text="Who gave the identifier, such as the hospital whose record number it is.",
    )
    identifier_system = patient_identifier_system()
    identifier_value = forms.CharField(
        required=False,
        max_length=IDENTIFIER_MAX,
        label="Identifier",
        help_text=IDENTIFIER_HELP,
        widget=private(forms.TextInput()),
    )
    confirm_duplicates = forms.BooleanField(
        required=False, label=DUPLICATE_LABEL, help_text=DUPLICATE_HELP
    )

    groups = (
        *PatientDetailsForm.groups,
        (
            "Identifier",
            (
                ("identifier_scheme", "col-md-6"),
                ("identifier_issuer", "col-md-6"),
                ("identifier_system", "col-12"),
                ("identifier_value", "col-12"),
            ),
        ),
        ("Confirm", (("confirm_duplicates", "col-12"),)),
    )

    @sensitive_variables()
    def __init__(self, *args, duplicates=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["identifier_scheme"].queryset = offered_schemes()
        offer_systems(self, "identifier_system")
        offer_confirmation(self, duplicates)
        self.order_fields([name for _legend, layout in self.groups for name, _css in layout])

    @sensitive_variables()
    def clean(self):
        data = super().clean()
        scheme, value = data.get("identifier_scheme"), data.get("identifier_value")
        if scheme and not value:
            self.add_error("identifier_value", "Give the identifier, or choose no scheme.")
        elif value and not scheme:
            self.add_error("identifier_scheme", "Choose the identifier's scheme.")
        elif (data.get("identifier_issuer") or data.get("identifier_system")) and not scheme:
            self.add_error("identifier_scheme", "Choose the identifier's scheme.")
        return data

    @sensitive_variables()
    def identifiers(self):
        data = self.cleaned_data
        if data.get("identifier_scheme") and data.get("identifier_value"):
            return [
                (
                    data["identifier_scheme"].pk,
                    data.get("identifier_issuer") or "",
                    data["identifier_value"],
                    *([system.pk] if (system := data.get("identifier_system")) else []),
                )
            ]
        return []


class PatientEditForm(PatientDetailsForm):
    """Correct details: every detail, a reason, and the revision the form showed."""

    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for change",
        help_text=f"{REASON_HELP} {NARRATIVE_HELP}",
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    groups = (*PatientDetailsForm.groups, ("Change record", (("reason", "col-12"),)))


class StatusForm(MessagesOnly, StyledForm, forms.Form):
    """Deactivate or reactivate a patient or an identifier: the reason and the revision shown."""

    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason",
        help_text=f"{REASON_HELP} {NARRATIVE_HELP}",
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    confirm_duplicates = forms.BooleanField(
        required=False, label=DUPLICATE_LABEL, help_text=DUPLICATE_HELP
    )

    @sensitive_variables()
    def __init__(self, *args, duplicates=False, **kwargs):
        super().__init__(*args, **kwargs)
        offer_confirmation(self, duplicates)


class IdentifierForm(MessagesOnly, GroupedForm, StyledForm, forms.ModelForm):
    scheme = SchemeChoiceField(queryset=None, label="Identifier scheme", empty_label="Choose")
    system = patient_identifier_system()
    confirm_duplicates = forms.BooleanField(
        required=False, label=DUPLICATE_LABEL, help_text=DUPLICATE_HELP
    )

    groups = (
        (
            "Identifier",
            (
                ("scheme", "col-md-6"),
                ("issuer", "col-md-6"),
                ("system", "col-12"),
                ("value", "col-12"),
            ),
        ),
        ("Confirm", (("confirm_duplicates", "col-12"),)),
    )

    class Meta:
        model = PatientIdentifier
        fields = ["scheme", "issuer", "system", "value"]
        widgets = {"value": private(forms.TextInput())}
        help_texts = {"value": IDENTIFIER_HELP}

    @sensitive_variables()
    def __init__(self, *args, duplicates=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["scheme"].queryset = offered_schemes()
        offer_systems(self, "system")
        offer_confirmation(self, duplicates)

    @sensitive_variables()
    def _post_clean(self):
        # The service checks and saves the identifier (patients.services.add_identifier); the
        # model form's own instance checks would read the key before it is computed.
        pass


class IdentifierCorrectionForm(MessagesOnly, StyledForm, forms.Form):
    """Correct how an identifier is written: the value typed again (never filled in: it is patient
    information), the issuer and external system as they stand, a reason and the revision the page
    showed."""

    value = forms.CharField(
        label="Identifier, as it should be written",
        max_length=IDENTIFIER_MAX,
        help_text=f"{IDENTIFIER_HELP} Type the whole value again.",
        widget=private(forms.TextInput()),
    )
    issuer = forms.CharField(
        label="Issuer",
        max_length=120,
        required=False,
        help_text="Who gave the identifier. Correct it here if it was written wrongly.",
    )
    system = patient_identifier_system()
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for correction",
        help_text=f"{REASON_HELP} {NARRATIVE_HELP}",
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    confirm_duplicates = forms.BooleanField(
        required=False, label=DUPLICATE_LABEL, help_text=DUPLICATE_HELP
    )

    @sensitive_variables()
    def __init__(self, *args, duplicates=False, current_system=None, **kwargs):
        super().__init__(*args, **kwargs)
        offer_systems(self, "system", current=current_system)
        offer_confirmation(self, duplicates)


class FindForm(MessagesOnly, StyledForm, forms.Form):
    """Find a patient by number or exact identifier: every staff role. Posted, never in the
    address."""

    text = forms.CharField(
        label="Patient number or identifier",
        max_length=IDENTIFIER_MAX,
        help_text="A patient number such as PT-000123, or an identifier's whole value. Spaces, "
        "hyphens and capitals do not matter; part of a value finds nothing.",
        widget=private(forms.TextInput()),
    )
    scheme = SchemeChoiceField(
        queryset=None,
        required=False,
        empty_label="Any scheme",
        label="Identifier scheme",
        help_text="With a scheme chosen, only identifiers of that scheme match, not a patient "
        "number.",
    )

    @sensitive_variables()
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["scheme"].queryset = patient_schemes()


class NameSearchForm(MessagesOnly, StyledForm, forms.Form):
    """Find a patient by name and date of birth: only staff who may see patient information.
    Posted, never in the address."""

    family_name = forms.CharField(
        label="Family name",
        max_length=80,
        min_length=NAME_MIN,
        help_text="The beginning of the family name, or part of another name. Letter case does "
        "not matter.",
        widget=private(forms.TextInput()),
    )
    given_names = forms.CharField(
        label="Given names",
        max_length=120,
        required=False,
        help_text="The beginning of the given names, to narrow the search.",
        widget=private(forms.TextInput()),
    )
    birth_date = forms.DateField(
        label="Date of birth",
        required=False,
        widget=private(forms.DateInput(attrs={"type": "date"})),
    )


class PatientFilter(ActiveFilter):
    """The Patients list's filters. No free-text search: a name typed there would go into the
    address; finding by number or identifier is posted (FindForm)."""

    sex = forms.ModelChoiceField(
        queryset=SexValue.objects.none(), required=False, empty_label="Any sex", label="Sex"
    )

    @sensitive_variables()
    def clean_q(self):
        return ""  # no free-text search (patients.views.patient_list drops one from the address)

    @sensitive_variables()
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["sex"].queryset = SexValue.objects.order_by(*SexValue._meta.ordering or ["pk"])


class DuplicateFilter(StyledForm, forms.Form):
    basis = forms.ChoiceField(
        label="Match by",
        required=False,
        choices=(
            ("", "All matches"),
            ("identifier", "Identifier"),
            ("name", "Name and date of birth"),
        ),
    )


class MergeChoiceForm(MessagesOnly, StyledForm, forms.Form):
    """Post patient numbers. Only validated database ids enter a comparison address."""

    patient_information_fields = ("keep_number", "merge_number")

    keep_number = forms.CharField(
        label="Record to keep",
        max_length=24,
        help_text="Patient number, for example PT-000123.",
        widget=private(forms.TextInput()),
    )
    merge_number = forms.CharField(
        label="Record to merge into it",
        max_length=24,
        help_text="Patient number of the duplicate.",
        widget=private(forms.TextInput()),
    )


class MergeForm(MessagesOnly, StyledForm, forms.Form):
    """Merge one patient record into another (patients.merging.merge_patients): the two records the
    page showed, what it showed (`evidence`, signed for the supervisor), the reason and the
    supervisor's confirmation."""

    patient_information_fields = ("reason", "confirm", "confirm_others")

    kept = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    merged = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    evidence = forms.CharField(widget=forms.HiddenInput, required=False, strip=False)
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        help_text=f"Explain how you verified the match. {NARRATIVE_HELP}",
        widget=private(forms.Textarea(attrs={"rows": 3})),
    )
    confirm_others = forms.BooleanField(
        required=False,
        label="I checked that the other patients listed are different people from this patient",
    )
    confirm = forms.BooleanField(
        label="I checked that both records are the same person",
        help_text="The merge is permanent. Only open cases can move again, with a reason.",
        error_messages={"required": "Confirm that both records are the same person."},
    )
