"""Forms of the export targets and of the outbound messages."""

from django import forms

from core.forms import REASON_HELP, ActiveFilter, GroupedForm, SearchFilter, StyledForm

from .models import FOLDER_MAX, NAME_MAX, REASON_MAX, ExportTarget
from .selectors import STATUSES


def _reason(label, help_text=REASON_HELP):
    return forms.CharField(
        label=label,
        max_length=REASON_MAX,
        help_text=help_text,
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class TargetFilter(ActiveFilter):
    active = forms.ChoiceField(
        required=False,
        choices=[("", "All statuses"), ("yes", "Active"), ("no", "Retired")],
        label="Status",
    )


class TargetForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("Export target", (("name", "col-md-6"), ("folder", "col-md-6"))),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    name = forms.CharField(
        max_length=NAME_MAX, help_text="The system that collects the files, as staff know it."
    )
    folder = forms.CharField(
        max_length=FOLDER_MAX,
        help_text="The folder's name on the server, such as interface-engine. Whoever runs the "
        "server creates it first.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )


class TargetEditForm(TargetForm):
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Clear to retire the target. Reports signed later are not queued for it, and "
        "messages still waiting are not sent.",
    )
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = _reason("Reason for change")


class MessageFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False,
        choices=[("", "All statuses"), *((key, label) for key, (label, _) in STATUSES.items())],
        label="Status",
    )
    target = forms.ModelChoiceField(
        required=False,
        queryset=ExportTarget.objects.all(),
        empty_label="All targets",
        label="Export target",
    )


class ResendForm(StyledForm, forms.Form):
    reason = _reason(
        "Reason for resending",
        "Why the file goes out again. Leave out patient names and identifiers.",
    )
