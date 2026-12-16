"""Forms of the code system pages: add and edit a code system, load its concepts, and filter the
lists."""

from django import forms

from core.forms import REASON_HELP, ActiveFilter, GroupedForm, StyledForm

from .loading import MAX_BYTES, read_concepts
from .models import VERSION_MAX, CodeSystem


class StatusFilter(ActiveFilter):
    active = forms.ChoiceField(
        required=False,
        choices=[("", "All statuses"), ("all", "All"), ("yes", "Active"), ("no", "Retired")],
        label="Status",
    )


class CodeSystemForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        ("Code system", (("name", "col-md-6"), ("address", "col-md-6"))),
        ("Licence", (("licence_note", "col-12"),)),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    class Meta:
        model = CodeSystem
        fields = ["name", "address", "licence_note"]
        widgets = {
            "address": forms.TextInput(attrs={"spellcheck": "false", "autocapitalize": "none"}),
            "licence_note": forms.Textarea(attrs={"rows": 3}),
        }


class CodeSystemEditForm(CodeSystemForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for change", help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2})
    )

    class Meta(CodeSystemForm.Meta):
        fields = ["name", "address", "licence_note", "is_active"]
        help_texts = {
            "is_active": "Clear to retire the code system. Its concepts and loads are kept, and "
            "no concepts can be loaded into it until it is active again."
        }


class ConceptLoadForm(GroupedForm, StyledForm, forms.Form):
    """A CSV file of concepts and the version it is. The file is read here, so a file that cannot
    be loaded is refused beside its field with the lines to correct."""

    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    version = forms.CharField(
        max_length=VERSION_MAX,
        help_text="The version of the code system this file holds, as its publisher names it, "
        "such as 2026-09 or 4.1.",
    )
    file = forms.FileField(
        label="Concept file",
        widget=forms.FileInput(attrs={"accept": ".csv,text/csv"}),
        help_text=f"CSV in UTF-8 of at most {MAX_BYTES // (1024 * 1024)} MB. The first row "
        "names the columns code and display; other columns are ignored. The file is the whole "
        "version: active concepts it leaves out are retired.",
    )
    reason = forms.CharField(
        label="Note",
        required=False,
        max_length=2000,
        help_text="Optional. Why this version is loaded, kept with the load. Do not name a "
        "patient here.",
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    groups = (
        ("Concepts", (("version", "col-md-4"), ("file", "col-12"))),
        ("Change record", (("reason", "col-12"),)),
    )

    def clean_file(self):
        return read_concepts(self.cleaned_data["file"])
