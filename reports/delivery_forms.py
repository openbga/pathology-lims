"""Inputs to the report copy and delivery actions. None of these forms keeps typing."""

from datetime import UTC

from django import forms
from django.utils import timezone

from cases.days import laboratory_zone
from cases.forms import LabTimeField
from core.forms import StaffChoiceField, StyledForm
from core.lookups import RemoteSelect, role_holders, staff_label

from .delivery_selectors import active_affiliations
from .lookups import affiliation_label
from .models import DELIVERY_REASON_LIMIT, ENDPOINT_LIMIT, DeliveryMethod


class AffiliationField(forms.ModelChoiceField):
    def label_from_instance(self, link):
        return affiliation_label(link)


class ChooseCopyForm(StyledForm, forms.Form):
    case_seen = forms.CharField(widget=forms.HiddenInput, max_length=64, strip=False)
    affiliation_id = AffiliationField(
        label="Clinician and destination",
        queryset=None,
        widget=RemoteSelect("report-affiliations"),
        help_text="Search by clinician, organization or site. Check the exact site or choose "
        "Whole organization.",
        error_messages={"invalid_choice": "Choose an active clinician and destination."},
    )
    method = forms.ChoiceField(
        label="Delivery method",
        choices=[("", "Choose a method"), *DeliveryMethod.choices],
        error_messages={"invalid_choice": "Choose Portal, Print or Fax."},
    )

    def __init__(self, *args, reader, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["affiliation_id"].queryset = active_affiliations(reader)


class ReviewedForm(StyledForm, forms.Form):
    seen = forms.CharField(widget=forms.HiddenInput, max_length=64, strip=False)


class CheckboxInput(forms.CheckboxInput):
    """Only the checked value this widget sends. Keep the shared checkbox template."""

    def value_from_datadict(self, data, files, name):
        if hasattr(data, "getlist"):
            return data.getlist(name) == ["on"]
        return data.get(name) == "on"


class ConfirmCopyForm(ReviewedForm):
    case_seen = forms.CharField(widget=forms.HiddenInput, max_length=64, strip=False)
    # These values are validated by ChooseCopyForm on both steps.
    affiliation_id = forms.IntegerField(widget=forms.HiddenInput)
    method = forms.CharField(widget=forms.HiddenInput)
    confirm_portal = forms.BooleanField(
        label=(
            "I confirm this organization may see the case, the signed report and later addenda "
            "in the portal."
        ),
        widget=CheckboxInput,
        error_messages={"required": "Confirm portal access before adding this recipient."},
    )

    def __init__(self, *args, portal, **kwargs):
        super().__init__(*args, **kwargs)
        if not portal:
            del self.fields["confirm_portal"]


class ReasonForm(ReviewedForm):
    reason = forms.CharField(
        label="Reason",
        max_length=DELIVERY_REASON_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text="Kept as written in the history. Leave out patient names and identifiers, "
        "clinician names and contact details.",
    )


class SenderField(StaffChoiceField):
    def label_from_instance(self, user):
        # Keep the same identifying username as the directory search on a redraw.
        return staff_label(user)


class DeliveryForm(ReasonForm):
    sender_id = SenderField(
        label="Sent by",
        queryset=role_holders(),
        widget=RemoteSelect("role-holders"),
        required=False,
        help_text="Choose the staff member who sent this copy. The record also names you as "
        "the person recording it.",
    )
    sent_at = LabTimeField(
        label="Sent at",
        widget=forms.DateTimeInput(
            attrs={"type": "datetime-local", "step": "1"}, format="%Y-%m-%dT%H:%M:%S"
        ),
        help_text="Enter when the copy was sent, from sign-out through now. Include seconds "
        "for a delivery in the signing minute.",
    )
    occurrence = forms.ChoiceField(
        label="Which occurrence?",
        help_text="The clock showed this time twice. Choose when the copy was sent.",
    )
    endpoint = forms.CharField(
        label="Destination used",
        max_length=ENDPOINT_LIMIT,
        widget=forms.Textarea(attrs={"rows": 2, "autocomplete": "off"}),
    )
    confirm_endpoint = forms.BooleanField(
        label="I checked the destination used for this recipient and delivery method.",
        widget=CheckboxInput,
        error_messages={"required": "Confirm the destination used for this copy."},
        help_text="If you need to fix an entry, check the destination again before saving.",
    )
    field_order = ["sender_id", "sent_at", "occurrence", "endpoint", "reason", "confirm_endpoint"]

    def __init__(self, *args, reader, destination, **kwargs):
        super().__init__(*args, **kwargs)
        self.latest = destination.latest
        self.fields["sender_id"].empty_label = f"Me ({staff_label(reader)})"
        if not self.latest:
            del self.fields["reason"]
        elif not self.latest.voided:
            # Never silently substitute the recorder if the previous sender is now inactive.
            self.fields["sender_id"].required = True
            self.fields["sender_id"].empty_label = "Choose the sender"
            self.initial.update(
                sender_id=self.latest.sender_id,
                sent_at=self.latest.sent_at,
                endpoint=self.latest.endpoint,
            )
        if destination.party.method == DeliveryMethod.FAX:
            hint = "Enter the fax number used."
        else:
            hint = "Enter the postal address or hand delivery location used."
        self.fields["endpoint"].help_text = f"{hint} Leave out patient names and identifiers."
        self._clock_choice()

    def _clock_choice(self):
        """A repeated laboratory time needs an explicit choice between the two instants."""
        raw = self["sent_at"].value()
        if isinstance(raw, str):
            try:
                local = self.fields["sent_at"].to_python(raw)
            except forms.ValidationError:
                local = None  # the time field reports this, including a skipped clock hour
        else:
            local = timezone.localtime(self.initial["sent_at"], laboratory_zone()) if raw else None
        if local is None or local.replace(fold=0).utcoffset() == local.replace(fold=1).utcoffset():
            del self.fields["occurrence"]
            return
        self.fields["occurrence"].choices = [
            ("", "Choose an occurrence"),
            ("first", f"First (UTC{local.replace(fold=0):%z})"),
            ("second", f"Second (UTC{local.replace(fold=1):%z})"),
        ]
        if not self.is_bound:
            self.initial["occurrence"] = "second" if local.fold else "first"

    def clean(self):
        data = super().clean()
        sent = data.get("sent_at")
        if sent:
            if data.get("occurrence") == "second":
                sent = sent.replace(fold=1)
            # The widget shows seconds. Preserve a saved instant's fractional seconds when
            # correcting only the sender or endpoint, comparing on the absolute time line.
            if self.latest and self.latest.sent_at:
                old = self.latest.sent_at
                if sent.astimezone(UTC) == old.astimezone(UTC).replace(microsecond=0):
                    sent = old
            data["sent_at"] = sent
        return data
