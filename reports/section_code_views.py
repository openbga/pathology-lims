"""Report section codes (Setup): the laboratory's code for each section of a report version's data
copy, and the form that changes them. The keepers of the reference lists read and change them
(catalog.permissions), checked again in reports.section_codes on the account as it holds it."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from catalog.permissions import require_catalog_keeper
from catalog.views import _contention, _errors
from core import demo
from core.concurrency import one_reading, reading_account
from core.forms import REASON_HELP, GroupedForm, StyledForm
from core.lab_profile_views import menu_reading
from core.models import Lab

from . import section_codes as service
from .data_copy import SECTIONS
from .models import SECTION_CODE_MAX, SECTION_REASON_MAX, SECTION_SYSTEM_MAX, SectionCodes

TITLE = "Report section codes"
SECTION = "Setup"
SYSTEM = "Code system address"


class SectionCodesForm(GroupedForm, StyledForm, forms.Form):
    expected_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    system = forms.CharField(
        label=SYSTEM,
        required=False,
        max_length=SECTION_SYSTEM_MAX,
        help_text="The address the code system's publisher gives it, such as "
        "https://example.org/codes or urn:oid:1.2.3. Leave it blank for your own codes.",
    )
    reason = forms.CharField(
        label="Reason for change",
        max_length=SECTION_REASON_MAX,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    groups = (
        ("Code system", (("system", "col-12"),)),
        ("Codes", tuple((key, "col-md-6") for key in SECTIONS)),
        ("Reason", (("reason", "col-12"),)),
    )

    def codes(self):
        return {key: self.cleaned_data[key] for key in SECTIONS}


for _key, _label in SECTIONS.items():
    SectionCodesForm.base_fields[_key] = forms.CharField(
        label=_label, required=False, max_length=SECTION_CODE_MAX
    )


def _history(sets):
    """Every set, oldest first, with what it changed from the one before."""
    entries, system, codes = [], "", {}
    for row in sets:
        changes = [
            (label, codes.get(key), row.codes.get(key))
            for key, label in SECTIONS.items()
            if codes.get(key) != row.codes.get(key)
        ]
        if system != row.system:
            changes.insert(0, (SYSTEM, system, row.system))
        entries.append(
            {
                "title": f"Revision {row.revision} saved",
                "at": row.saved_at,
                "actor": row.saved_by,
                "reason": row.reason,
                "changes": changes,
            }
        )
        system, codes = row.system, row.codes
    return entries


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
@require_GET
def section_codes(request):
    with one_reading():
        reader = reading_account(request)
        require_catalog_keeper(reader)
        roles = menu_reading(request, reader)
        sets = list(SectionCodes.objects.select_related("saved_by").order_by("revision"))
        lab = Lab.objects.filter(pk=1).first()
        demonstration = lab is not None and demo.is_sealed(lab)
    latest = sets[-1] if sets else None
    own = latest.codes if latest else {}
    return render(
        request,
        "reports/section_codes.html",
        {
            "page_title": TITLE,
            "latest": latest,
            "rows": [(label, own.get(key)) for key, label in SECTIONS.items()],
            "history": _history(sets),
            "demonstration": demonstration,
            **roles,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def section_codes_edit(request):
    require_catalog_keeper(request.user)
    latest = service.current()
    form = SectionCodesForm(
        request.POST if request.method == "POST" else None,
        initial={
            "expected_revision": latest.revision if latest else 0,
            "system": latest.system if latest else "",
            **(latest.codes if latest else {}),
        },
    )
    back = reverse("reports:section_codes")
    if request.method == "POST" and form.is_valid():
        try:
            service.save_section_codes(
                actor=request.user,
                expected_revision=form.cleaned_data["expected_revision"],
                system=form.cleaned_data["system"],
                codes=form.codes(),
                reason=form.cleaned_data["reason"],
            )
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, "Section codes saved for reports signed from now on.")
            return redirect(back)
    title = "Edit section codes"
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": title,
            "submit_label": "Save codes",
            "form": form,
            "crumbs": [(SECTION, None), (TITLE, back), (title, None)],
            "cancel_url": back,
        },
    )
