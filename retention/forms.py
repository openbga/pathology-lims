"""Forms of the Retention rules page and of a case's retention hold."""

from django import forms

from cases.models import NARRATIVE_HELP
from core.forms import REASON_HELP, GroupedForm, StyledForm

from .models import (
    PERIOD_MAX,
    REASON_MAX,
    SOURCE_MAX,
    ItemType,
    PeriodUnit,
    RetentionRule,
    StartEvent,
)

STARTS_HELP = RetentionRule._meta.get_field("starts_from").help_text
SOURCE_HELP = RetentionRule._meta.get_field("source").help_text
HOLD_HELP = f"Why the case's items are kept whatever their dates. {NARRATIVE_HELP}"


class RuleForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("Items", (("item_type", "col-md-6"),)),
        ("Period", (("amount", "col-md-4"), ("unit", "col-md-8"), ("starts_from", "col-12"))),
        ("Source", (("source", "col-12"),)),
    )

    item_type = forms.ChoiceField(
        label="Item type",
        choices=[("", "Choose an item type"), *ItemType.choices],
        help_text="The kind of item the rule covers. It never changes once saved.",
    )
    amount = forms.IntegerField(
        label="Period",
        min_value=1,
        max_value=PERIOD_MAX["days"],
        help_text="A whole number: up to 100 years, 1,200 months or 36,500 days.",
    )
    unit = forms.ChoiceField(
        label="Unit", choices=PeriodUnit.choices, initial=PeriodUnit.YEARS, widget=forms.RadioSelect
    )
    starts_from = forms.ChoiceField(
        label="Counted from",
        choices=StartEvent.choices,
        initial=StartEvent.RECEIPT,
        widget=forms.RadioSelect,
        help_text=STARTS_HELP,
    )
    source = forms.CharField(label="Source", max_length=SOURCE_MAX, help_text=SOURCE_HELP)


class RuleEditForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("Period", (("amount", "col-md-4"), ("unit", "col-md-8"), ("starts_from", "col-12"))),
        ("Source", (("source", "col-12"),)),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    amount = RuleForm.base_fields["amount"]
    unit = RuleForm.base_fields["unit"]
    starts_from = RuleForm.base_fields["starts_from"]
    source = RuleForm.base_fields["source"]
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Clear to retire the rule: it then gives no retain-until dates.",
    )
    reason = forms.CharField(
        label="Reason for change", help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2})
    )


class HoldForm(StyledForm, forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=REASON_MAX,
        help_text=HOLD_HELP,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class ReleaseForm(StyledForm, forms.Form):
    hold = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for release",
        max_length=REASON_MAX,
        help_text=f"Why the case's items may follow their retain-until dates again. "
        f"{NARRATIVE_HELP}",
        widget=forms.Textarea(attrs={"rows": 3}),
    )
