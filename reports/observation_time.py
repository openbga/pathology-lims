"""The actual time of a report handoff or contact, in the laboratory's clock."""

from datetime import UTC

from django import forms
from django.utils import timezone

from cases.days import laboratory_zone
from cases.forms import LabTimeField


def time_field(label, help_text):
    return LabTimeField(
        label=label,
        widget=forms.DateTimeInput(
            attrs={"type": "datetime-local", "step": "1"}, format="%Y-%m-%dT%H:%M:%S"
        ),
        help_text=help_text,
    )


def clock_choice(form, field):
    """A repeated laboratory time needs an explicit choice between the two instants."""
    raw = form[field].value()
    if isinstance(raw, str):
        try:
            local = form.fields[field].to_python(raw)
        except forms.ValidationError:
            local = None  # the time field reports this, including a skipped clock hour
    else:
        local = timezone.localtime(form.initial[field], laboratory_zone()) if raw else None
    if local is None or local.replace(fold=0).utcoffset() == local.replace(fold=1).utcoffset():
        del form.fields["occurrence"]
        return
    form.fields["occurrence"].choices = [
        ("", "Choose an occurrence"),
        ("first", f"First (UTC{local.replace(fold=0):%z})"),
        ("second", f"Second (UTC{local.replace(fold=1):%z})"),
    ]
    if not form.is_bound:
        form.initial["occurrence"] = "second" if local.fold else "first"


def exact_time(data, field, previous):
    """The widget shows seconds. Preserve a saved instant's fractional seconds
    when correcting other details, comparing on the absolute time line."""
    actual = data.get(field)
    if actual:
        if data.get("occurrence") == "second":
            actual = actual.replace(fold=1)
        if previous and actual.astimezone(UTC) == previous.astimezone(UTC).replace(microsecond=0):
            actual = previous
        data[field] = actual
    return data
