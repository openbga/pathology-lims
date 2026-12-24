"""Forms of the external systems register, and of the image link of one slide."""

from django import forms

from core.forms import REASON_HELP, ActiveFilter, GroupedForm, StyledForm

from .addresses import ADDRESS_MAX
from .models import NAME_MAX, REASON_MAX, ExternalSystem
from .selectors import active_systems

NO_PATIENT = "Never include a patient's name, a password or a sign-in token."


def _address(label, help_text):
    # Text, not forms.URLField: external_systems.addresses says what is wrong with an address.
    return forms.CharField(
        label=label,
        max_length=ADDRESS_MAX,
        help_text=help_text,
        widget=forms.URLInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )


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
        max_length=NAME_MAX, help_text="The name staff see, such as the slide image system."
    )
    address = _address(
        "Web address",
        "Starts with https://. Image links must be on this address's host.",
    )


class SystemEditForm(SystemForm):
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Clear to retire the system. Its image links are kept and stop opening.",
    )
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = _reason("Reason for change")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields[
            "address"
        ].help_text += " Links on another host stop opening until the address matches again."


class ImageForm(StyledForm, forms.Form):
    system = forms.ModelChoiceField(
        label="External system",
        queryset=ExternalSystem.objects.none(),
        empty_label="Choose an external system",
        error_messages={"invalid_choice": "Choose an active external system."},
    )
    address = _address(
        "Image address",
        f"Copy it from the image system. {NO_PATIENT}",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["system"].queryset = active_systems()


class ImageRemovalForm(StyledForm, forms.Form):
    reason = _reason("Reason for removal")
