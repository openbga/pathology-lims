"""Forms of the external systems register, of the image link of one slide and of the identifiers
other systems gave a case."""

from django import forms

from clients.models import IdentifierScheme
from core.forms import REASON_HELP, ActiveFilter, GroupedForm, StyledForm

from .addresses import ADDRESS_MAX
from .models import IDENTIFIER_MAX, NAME_MAX, REASON_MAX, ExternalSystem
from .selectors import active_systems, case_schemes, systems_offered

NO_PATIENT = "Never include a patient's name, a password or a sign-in token."


def _address(label, help_text):
    # Text, not forms.URLField: external_systems.addresses says what is wrong with an address.
    return forms.CharField(
        label=label,
        max_length=ADDRESS_MAX,
        help_text=help_text,
        widget=forms.URLInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )


class SystemChoiceField(forms.ModelChoiceField):
    def __init__(self, **kwargs):
        super().__init__(
            **{
                "label": "External system",
                "queryset": ExternalSystem.objects.none(),
                "error_messages": {"invalid_choice": "Choose an active external system."},
                **kwargs,
            }
        )

    def label_from_instance(self, system):
        return system.name if system.is_active else f"{system.name}, retired"


def _system():
    return SystemChoiceField(empty_label="Choose an external system")


def patient_identifier_system():
    """The external system a patient's identifier comes from, for the forms that record or correct
    one (patients.forms, cases.forms). Each calls offer_systems."""
    return SystemChoiceField(
        required=False,
        empty_label="No external system",
        help_text="The laboratory's other system the identifier comes from, if any.",
    )


def offer_systems(form, name, current=None):
    """Offer the active systems, and the identifier's `current` one (its id) even when retired. A
    laboratory with none to offer does not see the field, unless one was posted: a system retired
    while the form was open is then refused, not dropped."""
    offered = systems_offered(current)
    if offered.exists() or form.data.get(form.add_prefix(name)):
        form.fields[name].queryset = offered
    else:
        del form.fields[name]


def _reason(label, help_text=REASON_HELP):
    return forms.CharField(
        label=label,
        max_length=REASON_MAX,
        help_text=help_text,
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class SystemFilter(ActiveFilter):
    active = forms.ChoiceField(
        required=False,
        choices=[("", "All statuses"), ("yes", "Active"), ("no", "Retired")],
        label="Status",
    )


class SystemForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("External system", (("name", "col-md-6"), ("address", "col-12"))),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    name = forms.CharField(
        max_length=NAME_MAX,
        help_text="The name staff see, such as the slide image system or a hospital's orders.",
    )
    address = _address(
        "Web address",
        "Starts with https://. Image links must be on this address's host.",
    )


class SystemEditForm(SystemForm):
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Clear to retire the system. Its image links are kept and stop opening. "
        "Identifiers recorded from it stay on their cases and patients.",
    )
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = _reason("Reason for change")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields[
            "address"
        ].help_text += " Links on another host stop opening until the address matches again."


class ImageForm(StyledForm, forms.Form):
    system = _system()
    address = _address(
        "Image address",
        f"Copy it from the image system. {NO_PATIENT}",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["system"].queryset = active_systems()


class ImageRemovalForm(StyledForm, forms.Form):
    reason = _reason("Reason for removal")


class IdentifierForm(StyledForm, forms.Form):
    # Never kept as typing (accounts.kept): someone may type a patient's number here by mistake.
    patient_information_fields = ("value",)

    system = _system()
    scheme = forms.ModelChoiceField(
        label="Identifier scheme",
        queryset=IdentifierScheme.objects.none(),
        empty_label="Choose a scheme",
        error_messages={"invalid_choice": "Choose an active identifier scheme for cases."},
    )
    value = forms.CharField(
        label="Identifier",
        max_length=IDENTIFIER_MAX,
        help_text="Exactly as the other system writes it. Never a number that names the patient, "
        "such as a medical record or patient account number: record that on the patient.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["system"].queryset = active_systems()
        self.fields["scheme"].queryset = case_schemes()


class IdentifierRemovalForm(StyledForm, forms.Form):
    reason = _reason("Reason for removal")
