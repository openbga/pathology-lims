"""Forms of the Turnaround tab: the working days and holidays, and a turnaround target."""

import datetime

from django import forms
from django.core.exceptions import ValidationError

from core.forms import REASON_HELP, GroupedForm, StyledForm

from .models import HOLIDAYS_MAX, TARGET_DAYS_MAX, WEEKDAYS, StartsFrom
from .selectors import offered_case_types, offered_priorities
from .turnaround import HOLIDAY_NAME_MAX

WEEKDAY_CHOICES = [(day, day.capitalize()) for day in WEEKDAYS]
HOLIDAYS_HELP = (
    "One holiday per line: the date as YYYY-MM-DD, a space, then its name, for example "
    "2027-01-01 New Year's Day. Leave empty for none. A holiday is never a working day. "
    "Keep past holidays: Quality indicators counts the previous 12 months with them."
)


def holidays_text(holidays):
    """Stored holidays (catalog.turnaround.holiday_list) as the form's text, one per line."""
    return "\n".join(f"{item['date']} {item['name']}" for item in holidays)


def parse_holidays(text):
    """The form's text as (date, name) pairs, each line checked; errors name the line."""
    pairs, errors = [], []
    lines = [line.strip() for line in (text or "").splitlines()]
    lines = [line for line in lines if line]
    if len(lines) > HOLIDAYS_MAX:
        raise ValidationError(f"List at most {HOLIDAYS_MAX} holidays.")
    for number, line in enumerate(lines, start=1):
        day, _, name = line.partition(" ")
        try:
            day = datetime.date.fromisoformat(day)
        except ValueError:
            errors.append(f"Line {number}: start with the date as YYYY-MM-DD.")
            continue
        name = name.strip()
        if not name:
            errors.append(f"Line {number}: add the holiday's name after the date.")
        elif len(name) > HOLIDAY_NAME_MAX:
            errors.append(f"Line {number}: keep the name to {HOLIDAY_NAME_MAX} characters.")
        else:
            pairs.append((day, name))
    seen = set()
    for day, _ in pairs:
        if day in seen:
            errors.append(f"{day.isoformat()} is listed twice.")
        seen.add(day)
    if errors:
        raise ValidationError(errors)
    return pairs


class WorkingDaysForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("Working week", (("weekdays", "col-12"),)),
        ("Holidays", (("holidays", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    weekdays = forms.MultipleChoiceField(
        label="Working days of the week",
        choices=WEEKDAY_CHOICES,
        widget=forms.CheckboxSelectMultiple,
        help_text="The days the laboratory works. Turnaround targets count only these days.",
        error_messages={"required": "Choose at least one working day of the week."},
    )
    holidays = forms.CharField(
        label="Holidays",
        required=False,
        widget=forms.Textarea(attrs={"rows": 8, "spellcheck": "false"}),
        help_text=HOLIDAYS_HELP,
    )
    reason = forms.CharField(
        label="Reason for change",
        required=False,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, first=False, **kwargs):
        super().__init__(*args, **kwargs)
        if first:
            # The first save records the working week; there is nothing to give a reason for.
            del self.fields["reason"]
        else:
            self.fields["reason"].required = True

    def clean_holidays(self):
        return parse_holidays(self.cleaned_data.get("holidays"))


class TargetForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("Cases", (("case_type", "col-md-6"), ("priority", "col-md-6"))),
        ("Target", (("working_days", "col-md-4"), ("starts_from", "col-md-8"))),
        ("Change record", (("reason", "col-12"),)),
    )

    case_type = forms.ModelChoiceField(
        queryset=None, label="Case type", empty_label="Choose a case type"
    )
    priority = forms.ModelChoiceField(queryset=None, empty_label="Choose a priority")
    working_days = forms.IntegerField(
        label="Working days",
        min_value=1,
        max_value=TARGET_DAYS_MAX,
        help_text=f"From 1 to {TARGET_DAYS_MAX}. The case is due on this working day after the "
        "start day; the start day itself does not count.",
    )
    starts_from = forms.ChoiceField(
        label="Counted from",
        choices=StartsFrom.choices,
        initial=StartsFrom.RECEIVED,
        widget=forms.RadioSelect,
        help_text="The laboratory date the case was received, or the collection date on the "
        "requisition.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["case_type"].queryset = offered_case_types()
        self.fields["priority"].queryset = offered_priorities()


class TargetEditForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("Target", (("working_days", "col-md-4"), ("starts_from", "col-md-8"))),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    working_days = TargetForm.base_fields["working_days"]
    starts_from = TargetForm.base_fields["starts_from"]
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Clear to retire the target: it then gives no due dates. It can be made "
        "active again while no other target covers the same case type and priority.",
    )
    reason = forms.CharField(
        label="Reason for change", help_text=REASON_HELP, widget=forms.Textarea(attrs={"rows": 2})
    )
