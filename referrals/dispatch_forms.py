"""Input and confirmation for staff send-outs and exact return scans."""

from django import forms
from django.conf import settings
from django.core import signing
from django.utils.text import normalize_newlines

from core.forms import REASON_HELP, GroupedForm, StyledForm
from core.ids import whole_number
from custody.material import valid_id

from .dispatch_models import CARRIER_MAX, REASON_MAX, TEST_MAX, TRACKING_MAX

DETAILS_GROUP = (
    "Dispatch details",
    (
        ("test", "col-12"),
        ("sent_on", "col-md-4"),
        ("carrier", "col-md-4"),
        ("tracking_number", "col-md-4"),
    ),
)
REVIEW_SALT = "referrals.dispatch-page.review"


class RevisionChoiceField(forms.CharField):
    """Show current choices, leaving locked authorization and exact retries to the services."""

    widget = forms.Select

    def clean(self, value):
        value = whole_number(super().clean(value))
        if not valid_id(value):
            raise forms.ValidationError("Choose a location or laboratory from the list.")
        return value


class MultilineTextField(forms.CharField):
    def to_python(self, value):
        return super().to_python(normalize_newlines(value)) if value is not None else ""


class ExactScanInput(forms.TextInput):
    def format_value(self, value):
        # No response body may contain a failed scan, including form-level validation failures.
        return None


class EvidenceForm(StyledForm, forms.Form):
    token = forms.CharField(max_length=512, strip=False, widget=forms.HiddenInput)

    def clean(self):
        fields = super().clean()
        for name in self.fields:
            if name != "items" and len(self.data.getlist(name)) > 1:
                self.add_error(name, "Give one value.")
        return fields


class DispatchDetails(EvidenceForm):
    test = MultilineTextField(
        label="Test as written",
        strip=False,
        max_length=TEST_MAX,
        widget=forms.Textarea(attrs={"rows": 2, "autocomplete": "off"}),
        help_text="Enter the requested test exactly as written. Leave out patient identifiers.",
    )
    sent_on = forms.DateField(
        label="Date sent", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
    )
    carrier = forms.CharField(
        strip=False, max_length=CARRIER_MAX, widget=forms.TextInput(attrs={"autocomplete": "off"})
    )
    tracking_number = forms.CharField(
        strip=False,
        max_length=TRACKING_MAX,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
        help_text="Enter the complete tracking number, including leading zeroes.",
    )


class NewDispatchForm(GroupedForm, DispatchDetails):
    laboratory_revision_id = RevisionChoiceField(
        label="Referral laboratory", help_text="Check the address and outside location below."
    )
    items = forms.MultipleChoiceField(
        label="Blocks and slides",
        widget=forms.CheckboxSelectMultiple,
        error_messages={"invalid_choice": "Choose only available blocks and slides on this case."},
    )
    identifiers = forms.CharField(
        label="Blocks and slides",
        strip=False,
        widget=forms.Textarea(attrs={"rows": 6, "autocomplete": "off", "spellcheck": "false"}),
        help_text="Enter one full block or slide identifier per line, as shown below.",
    )
    groups = (
        ("Destination", (("laboratory_revision_id", "col-12"),)),
        DETAILS_GROUP,
        ("Material to send", (("items", "col-12"), ("identifiers", "col-12"))),
    )

    def __init__(self, *args, options, **kwargs):
        super().__init__(*args, **kwargs)
        self.available = tuple(item for item in options.items if not item.unavailable)
        field_limit = settings.DATA_UPLOAD_MAX_NUMBER_FIELDS
        # Only one roster control is rendered. The CSRF input uses the remaining slot.
        compact = (
            field_limit is not None and len(self.available) + len(self.fields) - 1 > field_limit
        )
        if self.is_bound:
            compact = "identifiers" in self.data
        self.compact = compact
        self.fields["laboratory_revision_id"].widget.choices = [
            ("", "Choose a referral laboratory"),
            *((lab.pk, f"{lab.code} · {lab.name}") for lab in options.laboratories),
        ]
        if compact:
            self.fields.pop("items")
        else:
            self.fields.pop("identifiers")
            self.fields["items"].choices = [
                (item.key, f"{item.identifier} · {item.location}") for item in self.available
            ]

    def selection(self):
        if not self.is_valid():
            return None
        values = self.cleaned_data.copy()
        if self.compact:
            if "items" in self.data:
                self.add_error("identifiers", "Use one method to choose the items.")
                return None
            keyed = {row.identifier: row.key for row in self.available}
            identifiers = values.pop("identifiers").splitlines()
            if any(identifier not in keyed for identifier in identifiers):
                self.add_error(
                    "identifiers", "Use only full identifiers of available items on this case."
                )
                return None
            values["items"] = [keyed[identifier] for identifier in identifiers]
        if not values["items"] or len(values["items"]) != len(set(values["items"])):
            self.add_error(
                "identifiers" if self.compact else "items", "Choose one or more different items."
            )
            return None
        return values

    def show_edited(self, selection):
        """Reopen the edits with the original evidence and the previously selected roster."""
        initial = dict(selection)
        if self.compact:
            current = {row.key: row.identifier for row in self.available}
            initial["identifiers"] = "\n".join(
                current[key] for key in initial["items"] if key in current
            )
        self.initial = initial


class ReviewForm(StyledForm, forms.Form):
    review = forms.CharField(strip=False, widget=forms.HiddenInput)

    @staticmethod
    def seal(actor, case_id, selection):
        values = selection | {"sent_on": selection["sent_on"].isoformat()}
        return signing.dumps([actor.pk, case_id, values], salt=REVIEW_SALT, compress=True)

    def selection(self, actor, case_id):
        if len(self.data.getlist("review")) != 1 or not self.is_valid():
            raise forms.ValidationError("Review the send-out before recording it.")
        try:
            account, case, values = signing.loads(self.cleaned_data["review"], salt=REVIEW_SALT)
        except signing.BadSignature:
            raise forms.ValidationError("Review the send-out before recording it.") from None
        if account != actor.pk or case != case_id:
            raise forms.ValidationError("Review the send-out before recording it.")
        values["sent_on"] = forms.DateField().clean(values["sent_on"])
        return values


class ReasonForm(EvidenceForm):
    reason = MultilineTextField(
        max_length=REASON_MAX,
        help_text=f"{REASON_HELP} Leave out patient identifiers.",
        widget=forms.Textarea(attrs={"rows": 2, "autocomplete": "off"}),
    )


class CorrectionForm(GroupedForm, DispatchDetails):
    reason = ReasonForm.base_fields["reason"]
    groups = (DETAILS_GROUP, ("Change record", (("reason", "col-12"),)))


class ReturnForm(EvidenceForm):
    location_revision_id = RevisionChoiceField(label="Return to")
    identifier = forms.CharField(
        label="Item identifier",
        strip=False,
        required=False,
        help_text=(
            "Scan or type the full identifier exactly as printed. Press Enter to record the return."
        ),
        widget=ExactScanInput(
            attrs={"autocomplete": "off", "autocorrect": "off", "spellcheck": "false"}
        ),
    )

    def show_locations(self, locations):
        self.fields["location_revision_id"].widget.choices = [
            ("", "Choose an internal location"),
            *((place.pk, f"{place} · revision {place.revision}") for place in locations),
        ]
