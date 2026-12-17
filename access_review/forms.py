"""Filters are record references, account choices and laboratory dates, never narrative."""

from django import forms

from accounts import confirmation
from accounts.models import User
from core.forms import SearchFilter, StyledForm
from core.ids import whole_number
from core.lookups import RemoteSelect
from core.models import AccessKind
from patients.models import Patient

from .activity import SOURCES, record_label
from .models import MAX_EVIDENCE, MAX_TEXT

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class PersonField(forms.ModelChoiceField):
    def __init__(self):
        super().__init__(
            label="Person",
            required=False,
            empty_label="Anyone",
            queryset=User.objects.only("username"),
            widget=RemoteSelect("review-person"),
        )


class ReviewFilter(SearchFilter):
    q = None
    sorts = ("time", "-time")
    date_ranges = ("date",)

    def clean(self):
        data = super().clean()
        first = next(iter(self.fields))
        # list_response adds an empty q even on lists without search.
        allowed = {*self.fields, "sort", "per_page", "page", "q"}
        if self.data.get("q") or any(
            key not in allowed
            or (hasattr(self.data, "getlist") and len(self.data.getlist(key)) != 1)
            for key in self.data
        ):
            self.add_error(first, "Clear the filters and choose each filter once.")
        if (self.data.get("sort") or "-time") not in self.sorts or not whole_number(
            self.data.get("page", "1")
        ):
            self.add_error(first, "Choose a valid page and sort order.")
        return data


class ActivityFilter(ReviewFilter):
    source = forms.ChoiceField(
        label="Activity", choices=[("", "All activity"), *SOURCES.items()], required=False
    )
    person = PersonField()
    patient = forms.ModelChoiceField(
        label="Patient number",
        queryset=Patient.objects.only("number"),
        widget=RemoteSelect("review-patient"),
        empty_label="Any patient",
        required=False,
    )
    kind = forms.ChoiceField(
        label="Kind of read",
        choices=[("", "Any kind"), *AccessKind.choices],
        required=False,
    )
    record_type = forms.ChoiceField(label="Record type", required=False)
    record = forms.RegexField(
        label="Record key",
        regex=r"^(?:[0-9]+|[\da-fA-F]{8}-(?:[\da-fA-F]{4}-){3}[\da-fA-F]{12})\Z",
        max_length=64,
        required=False,
        error_messages={"invalid": "Enter the whole key shown after the record type."},
    )
    date_from = forms.DateField(widget=DATE, label="From", required=False)
    date_to = forms.DateField(widget=DATE, label="Through", required=False)

    def __init__(self, data, *, types, report):
        super().__init__(data)
        if report:
            del self.fields[report]
        self.fields["record_type"].choices = [
            ("", "Any type"),
            *((name, record_label(name)) for name in sorted(types, key=record_label)),
        ]

    def clean(self):
        values = super().clean()
        if values.get("record") and not values.get("record_type"):
            self.add_error("record_type", "Choose the type of record for this key.")
        if values.get("kind") and values.get("source") not in ("", "read"):
            self.add_error("kind", "Choose Reads or All activity to filter by kind of read.")
        return values


class FindingFilter(ReviewFilter):
    sorts = (*ReviewFilter.sorts, "number", "-number")
    person = PersonField()
    date_from = forms.DateField(widget=DATE, label="Signed from", required=False)
    date_to = forms.DateField(widget=DATE, label="Through", required=False)


class ActivityPaging(forms.Form):
    """Carry the verified upper bounds with GET filters, alongside grid choices."""

    snapshot = forms.CharField(widget=forms.HiddenInput)
    sort = forms.CharField(widget=forms.HiddenInput)
    per_page = forms.CharField(widget=forms.HiddenInput)


class SignForm(StyledForm, forms.Form):
    evidence = forms.CharField(widget=forms.HiddenInput, max_length=MAX_EVIDENCE)
    findings = forms.CharField(
        label="Findings",
        max_length=MAX_TEXT,
        help_text="Leave out patient names, identifiers and clinical details.",
        widget=forms.Textarea(attrs={"rows": 4, "autocomplete": "off", "spellcheck": "false"}),
    )

    def __init__(self, *args, asks_code, **kwargs):
        super().__init__(*args, **kwargs)
        password = confirmation.password_field()
        password.help_text = "Enter your password each time you sign."
        password.error_messages["required"] = "Enter your password to sign the findings."
        self.fields[confirmation.PASSWORD_FIELD] = password
        if asks_code:
            self.fields[confirmation.CODE_FIELD] = confirmation.code_field()
