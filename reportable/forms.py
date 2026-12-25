"""Forms of the lists of reportable tumors and of the queue."""

from django import forms

from codes.models import CodeSystem
from core.forms import REASON_HELP, ActiveFilter, GroupedForm, SearchFilter, StyledForm

from .models import METHOD_MAX, REASON_MAX, REGISTRY_MAX, SOURCE_MAX, ReportableList, RuleKind
from .selectors import STATUSES
from .services import RULES_AT_ONCE


def _reason(label, help_text=REASON_HELP):
    return forms.CharField(
        label=label,
        max_length=REASON_MAX,
        help_text=help_text,
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class ListFilter(ActiveFilter):
    active = forms.ChoiceField(
        required=False,
        choices=[("", "All statuses"), ("yes", "Active"), ("no", "Retired")],
        label="Status",
    )


class RuleFilter(ListFilter):
    kind = forms.ChoiceField(
        required=False, choices=[("", "All rules"), *RuleKind.choices], label="Matches"
    )


class ListForm(GroupedForm, StyledForm, forms.Form):
    groups = (
        ("List", (("registry", "col-12"), ("source", "col-12"))),
        ("Status", (("is_active", "col-12"),)),
        ("Change record", (("reason", "col-12"),)),
    )

    registry = forms.CharField(
        max_length=REGISTRY_MAX, help_text="The registry the laboratory reports these tumors to."
    )
    source = forms.CharField(
        label="Source of the list",
        max_length=SOURCE_MAX,
        help_text="Where the registry says what is reportable: the document, its version and date.",
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class ListEditForm(ListForm):
    is_active = forms.BooleanField(
        label="Active",
        required=False,
        help_text="Clear to retire the list. Reports signed later are not matched with it. Cases "
        "already in the queue stay there.",
    )
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    reason = _reason("Reason for change")


class RulesForm(GroupedForm, StyledForm, forms.Form):
    groups = (("Rules", (("kind", "col-md-6"), ("system", "col-md-6"), ("values", "col-12"))),)

    kind = forms.ChoiceField(label="Matches", choices=RuleKind.choices)
    system = forms.ModelChoiceField(
        label="Code system",
        required=False,
        queryset=CodeSystem.objects.filter(is_active=True),
        empty_label="None",
        help_text="Needed for codes. Leave it empty for text.",
    )
    values = forms.CharField(
        label="Codes or text",
        help_text=f"One on each line, at most {RULES_AT_ONCE}. Text is found anywhere in a "
        "diagnosis, in capitals or not, also inside a longer word.",
        widget=forms.Textarea(attrs={"rows": 6, "spellcheck": "false", "autocapitalize": "none"}),
    )


class RetireForm(StyledForm, forms.Form):
    reason = _reason("Reason for retiring")


class QueueFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False,
        choices=[(key, label) for key, (label, _) in STATUSES.items()],
        label="Status",
    )
    list = forms.ModelChoiceField(
        required=False,
        queryset=ReportableList.objects.all(),
        empty_label="All registries",
        label="Registry",
    )


class ReportedForm(StyledForm, forms.Form):
    reported_on = forms.DateField(
        label="Reported on", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
    )
    method = forms.CharField(
        label="How it was reported",
        max_length=METHOD_MAX,
        help_text="For example the registry's website and its confirmation number. If an earlier "
        "report of this case was sent and never recorded, say so and when. Leave out patient names "
        "and identifiers.",
    )


class NotReportableForm(StyledForm, forms.Form):
    reason = _reason(
        "Why it is not reportable",
        "Kept with the case's entry. Leave out patient names and identifiers.",
    )


class ReturnForm(StyledForm, forms.Form):
    reason = _reason(
        "Reason for returning it",
        "Kept in the entry's history. Leave out patient names and identifiers.",
    )
