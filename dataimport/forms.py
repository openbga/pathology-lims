"""Choose a file, then confirm what its preview showed."""

from django import forms

from core.forms import StyledForm

from . import csvfile, importing


class FileForm(StyledForm, forms.Form):
    file = forms.FileField(
        label="CSV file",
        widget=forms.FileInput(attrs={"accept": ".csv,text/csv"}),
        help_text=(
            f"CSV in UTF-8, at most {csvfile.MAX_ROWS:,} rows and {csvfile.MAX_BYTES // 1024} KB. "
            "Nothing is saved until you review it."
        ),
    )

    def clean_file(self):
        return importing.read_upload(self.cleaned_data["file"])


class ImportForm(StyledForm, forms.Form):
    """The previewed file, signed for the account that previewed it, and the reason."""

    upload = forms.CharField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for change",
        max_length=2000,
        help_text=(
            "Kept in the history of every record the file changes. Leave out patient details."
        ),
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, needs_reason, **kwargs):
        super().__init__(*args, **kwargs)
        if not needs_reason:
            del self.fields["reason"]
