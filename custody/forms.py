"""Location details and evidence for a single custody action."""

from django import forms

from catalog.forms import CodeField, StatusFilter
from catalog.models import CODE_HELP, CODE_MAX, code_format
from core.forms import REASON_HELP, GroupedForm, StaffChoiceField, StyledForm
from core.lookups import RemoteSelect, role_holders

from .models import LocationKind


class LocationFilter(StatusFilter):
    kind = forms.ChoiceField(
        required=False, choices=[("", "Any kind"), *LocationKind.choices], label="Kind"
    )


class SingleValueForm(StyledForm, forms.Form):
    def clean(self):
        data = super().clean()
        if hasattr(self.data, "getlist") and any(
            len(self.data.getlist(name)) > 1 for name in self.fields
        ):
            self.add_error(None, "Submit one value for each field.")
        return data


class LocationForm(GroupedForm, SingleValueForm):
    code = CodeField(
        max_length=CODE_MAX,
        validators=[code_format],
        help_text=f"{CODE_HELP} The code is permanent.",
    )
    name = forms.CharField(max_length=120)
    kind = forms.ChoiceField(choices=[("", "Choose a kind"), *LocationKind.choices])
    groups = (
        ("Location", (("name", "col-md-8"), ("code", "col-md-4"), ("kind", "col-md-8"))),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )


class LocationEditForm(LocationForm):
    code = None
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Clear to retire this location. Items can still be moved from it.",
    )
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for change",
        max_length=1000,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class HandoverForm(SingleValueForm):
    token = forms.CharField(max_length=512, strip=False, widget=forms.HiddenInput)
    destination_id = forms.IntegerField(
        label="Destination", min_value=1, max_value=2**63 - 1, widget=forms.Select
    )
    receiver_id = StaffChoiceField(
        label="Receiving staff member",
        required=False,
        queryset=role_holders(),
        widget=RemoteSelect("role-holders"),
        empty_label="Leave blank",
        help_text="Leave blank if you are moving the item yourself or recording a transfer "
        "between the laboratory and an outside location.",
    )

    def show_locations(self, locations, *, keep=None, received=False):
        choices = list(self.destination_choices)
        if received:
            choices = [choice for choice in choices if choice[0] != 0]
            self.fields["destination_id"].help_text = (
                "Keep the current location or choose an active location inside the laboratory."
                if keep
                else "Use the consultation return to send a received item outside the laboratory."
            )
            if not keep:
                self.fields[
                    "receiver_id"
                ].help_text = "Leave blank if you are moving the item yourself."
        if keep is not None:
            choices.insert(1, (keep.pk, "Keep current location"))
        choices.extend((place.pk, str(place)) for place in locations if place != keep)
        self.fields["destination_id"].widget.choices = choices

    destination_choices = (("", "Choose an active location"),)

    def submission(self):
        values = self.cleaned_data.copy()
        receiver = values["receiver_id"]
        values["receiver_id"] = receiver.pk if receiver else None
        return values


class CorrectionForm(HandoverForm):
    destination_choices = (("", "Choose a location"), (0, "Unknown"))
    destination_id = forms.IntegerField(
        label="Corrected location",
        min_value=0,
        max_value=2**63 - 1,
        widget=forms.Select,
        help_text="Keep the location to correct only the handler. "
        "Choose Unknown if the location was unknown.",
    )
    receiver_id = StaffChoiceField(
        label="Corrected staff handler",
        required=False,
        queryset=role_holders(),
        widget=RemoteSelect("role-holders"),
        empty_label="Keep the recorded handler",
    )
    reason = forms.CharField(
        label="Reason for correction",
        max_length=1000,
        help_text="Explain the correction. Leave out patient details.",
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    def clean_destination_id(self):
        return self.cleaned_data["destination_id"] or None
