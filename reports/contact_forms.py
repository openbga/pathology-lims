"""Dated human contacts. Nothing entered here is eligible for kept typing."""

from django import forms

from core.lookups import RemoteSelect, role_holders
from requisitions.selectors import available_contacts

from . import observation_time
from .delivery_forms import ReasonForm, SenderField
from .models import ContactMethod


class RecipientField(forms.ModelChoiceField):
    def label_from_instance(self, contact):
        return f"{contact.name} (record {contact.pk})"


class ContactForm(ReasonForm):
    sender_id = SenderField(
        label="Told by",
        queryset=role_holders(),
        empty_label="Choose a staff member",
        widget=RemoteSelect("role-holders"),
        help_text="Choose the staff member who told the client. You are also recorded as the "
        "person making this entry.",
        error_messages={"invalid_choice": "Choose an active laboratory staff member."},
    )
    recipient_id = RecipientField(
        label="Client contact",
        queryset=None,
        empty_label="Choose the person told",
        widget=forms.Select(attrs={"autocomplete": "off"}),
        help_text="Choose the person reached at the ordering organization or site. Follow your "
        "laboratory’s policy to check who may receive the information.",
        error_messages={"invalid_choice": "Choose an active contact for this order."},
    )
    method = forms.ChoiceField(
        label="Method",
        choices=[("", "Choose a method"), *ContactMethod.choices],
        error_messages={"invalid_choice": "Choose how the client was told."},
    )
    occurred_at = observation_time.time_field(
        label="Contact time",
        help_text="When the client was told, from original sign-out through now. Include "
        "seconds for a contact in the first minute.",
    )
    occurrence = forms.ChoiceField(
        label="Which occurrence?",
        error_messages={"invalid_choice": "Choose the first or second occurrence."},
        help_text="The clock showed this time twice. Choose when the client was told.",
    )
    field_order = ["sender_id", "recipient_id", "method", "occurred_at", "occurrence", "reason"]

    def __init__(self, *args, reader, review, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["recipient_id"].queryset = available_contacts(reader, review.version["case_id"])
        self.prior = review.prior
        if self.prior:
            self.initial.update(
                {
                    key: self.prior[key]
                    for key in ("sender_id", "recipient_id", "method", "occurred_at")
                }
            )
        else:
            self.initial["sender_id"] = reader.pk
            del self.fields["reason"]
        observation_time.clock_choice(self, "occurred_at")

    def clean(self):
        previous = self.prior["occurred_at"] if self.prior else None
        return observation_time.exact_time(super().clean(), "occurred_at", previous)
