"""Forms of the archive pages."""

from django import forms

from cases.models import NARRATIVE_HELP
from catalog.models import CODE_MAX
from core.forms import REASON_HELP, GroupedForm, SearchFilter, StyledForm

from .models import PLACE_MAX, REASON_MAX, Box

CODE_HELP = Box._meta.get_field("code").help_text
SCAN_HELP = "Scan or type the full identifier in uppercase, including hyphens. Press Enter."


def _place(label, help_text, required=True):
    return forms.CharField(
        label=label, max_length=PLACE_MAX, required=required, help_text=help_text
    )


class BoxForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("Box", (("code", "col-md-6"),)),
        ("Position", (("room", "col-12"), ("cabinet", "col-md-6"), ("drawer", "col-md-6"))),
    )

    code = forms.CharField(label="Box code", max_length=CODE_MAX, help_text=CODE_HELP)
    room = _place("Room", "The room the box is kept in, as the laboratory names it.")
    cabinet = _place("Cabinet", "The cabinet, rack or shelf unit in that room.")
    drawer = _place("Drawer", "Optional. The drawer or shelf within the cabinet.", required=False)


class MoveForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("New position", (("room", "col-12"), ("cabinet", "col-md-6"), ("drawer", "col-md-6"))),
        ("Change record", (("reason", "col-12"),)),
    )

    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    room = BoxForm.base_fields["room"]
    cabinet = BoxForm.base_fields["cabinet"]
    drawer = BoxForm.base_fields["drawer"]
    reason = forms.CharField(
        label="Reason for move",
        max_length=REASON_MAX,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class ScanForm(StyledForm, forms.Form):
    # No maxlength: a longer, invalid scan must not become a shorter valid one in the browser.
    identifier = forms.CharField(
        label="Identifier",
        strip=False,
        help_text=SCAN_HELP,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "off",
                "autofocus": True,
                "autocorrect": "off",
                "spellcheck": "false",
            }
        ),
    )


class RemoveForm(StyledForm, forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=REASON_MAX,
        help_text=f"Why the item leaves the box, for example filed in error. {NARRATIVE_HELP}",
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class BoxFilter(SearchFilter):
    pass
