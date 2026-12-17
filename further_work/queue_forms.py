"""Filters shared by further-work queues and the dashboard figures."""

from django import forms

from catalog.models import Priority
from core.forms import SearchFilter

from .models import Kind

GROUPS = {
    "levels": ("Levels and recuts", (Kind.LEVEL, Kind.DEEPER, Kind.RECUT, Kind.UNSTAINED)),
    Kind.SPECIAL: ("Special stains", (Kind.SPECIAL,)),
    Kind.IHC: ("Immunohistochemistry", (Kind.IHC,)),
    Kind.ISH: ("In situ hybridization", (Kind.ISH,)),
}


class OrderFilter(SearchFilter):
    priority = forms.ModelChoiceField(
        queryset=Priority.objects.order_by("-is_active", "position", "name", "pk"),
        required=False,
        empty_label="Any priority",
    )
    ahead = forms.ChoiceField(
        label="Priority order",
        required=False,
        choices=(("", "Any priority order"), ("yes", "Ahead of the default priority")),
    )
    ordered_before = forms.DateField(
        label="Ordered before",
        required=False,
        input_formats=("%Y-%m-%d",),
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="Only orders placed before this date in the laboratory's time zone.",
    )


class BenchFilter(OrderFilter):
    kind = forms.ChoiceField(
        label="Request group",
        choices=(("", "All request groups"), *((code, name) for code, (name, _) in GROUPS.items())),
        required=False,
    )
