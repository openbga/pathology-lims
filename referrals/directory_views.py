"""Staff pages for referral laboratories, independent of case work."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods

from catalog.forms import StatusFilter
from core.concurrency import one_reading, reading_account
from core.grids import chosen_query
from core.lab_profile_views import menu_reading
from core.lists import list_response, return_list_params
from custody.material import valid_id
from custody.models import LocationKind

from . import directory
from .directory_forms import LaboratoryEditForm, LaboratoryForm
from .permissions import can_manage_laboratories, require_laboratory_manager

LIST = "referrals:laboratory-list"
DETAIL = "referrals:laboratory-detail"
EDIT = "referrals:laboratory-edit"
TITLE = "Referral laboratories"
COLUMNS = {
    "name": ("name", "code"),
    "code": "code",
    "place": "location__name",
    "is_active": "is_active",
}


def _laboratory(reader, pk):
    if not valid_id(pk):
        raise Http404
    return get_object_or_404(directory.laboratories(reader), pk=pk)


def _location_available(laboratory):
    return (
        laboratory.location.is_active
        and laboratory.location.kind == LocationKind.EXTERNAL
        and laboratory.current_location_revision_id is not None
    )


def _record_url(route, params, pk=None):
    return reverse(
        route,
        args=[pk] if pk is not None else None,
        query={"list": params} if params else None,
    )


def _errors(form, error):
    if hasattr(error, "error_dict"):
        for field, errors in error.error_dict.items():
            if field == "location":
                field = "location_revision_id"
            form.add_error(field if field in form.fields else None, errors)
    else:
        form.add_error(None, error)


@transaction.non_atomic_requests
@login_required
@require_GET
def laboratory_list(request):
    with one_reading():
        reader = reading_account(request)
        can_manage = can_manage_laboratories(reader)
        return list_response(
            request,
            queryset=directory.laboratories(reader),
            columns=COLUMNS,
            default_sort="name",
            form_class=StatusFilter,
            search_fields=("code", "name", "address", "location__code", "location__name"),
            template="referrals/directory_list.html",
            title=TITLE,
            inline=("active",),
            placeholder="Search by name, code, address or location",
            extra={
                "create_url": _record_url(
                    "referrals:laboratory-create", chosen_query(request).urlencode()
                )
                if can_manage
                else "",
                **menu_reading(request, reader),
            },
        )


@transaction.non_atomic_requests
@login_required
@require_GET
def laboratory_detail(request, pk):
    with one_reading():
        reader = reading_account(request)
        laboratory = _laboratory(reader, pk)
        available = _location_available(laboratory)
        params = request.GET.get("list", "")
        return render(
            request,
            "referrals/directory_detail.html",
            {
                "page_title": laboratory.name,
                "laboratory": laboratory,
                "list_url": reverse(LIST, query=return_list_params(request, StatusFilter)),
                "edit_url": _record_url(EDIT, params, pk)
                if can_manage_laboratories(reader) and (available or laboratory.is_active)
                else "",
                "location_available": available,
                "history": list(
                    laboratory.revisions.select_related("actor", "location_revision").order_by(
                        "revision"
                    )
                ),
                **menu_reading(request, reader),
            },
        )


def _editor(request, pk):
    with one_reading():
        reader = reading_account(request)
        require_laboratory_manager(reader)
        laboratory = _laboratory(reader, pk) if pk is not None else None
        roles = menu_reading(request, reader)
        locations = list(directory.external_locations(reader)) if laboratory is None else []
    return laboratory, locations, roles


@transaction.non_atomic_requests
@sensitive_post_parameters()
@login_required
@require_http_methods(["GET", "POST"])
def laboratory_form(request, pk=None):
    laboratory, locations, roles = _editor(request, pk)
    available = _location_available(laboratory) if laboratory else bool(locations)
    retirement_only = laboratory is not None and not available
    if laboratory is None:
        title, submit_label = "New referral laboratory", "Create referral laboratory"
    elif retirement_only and laboratory.is_active:
        title = submit_label = "Retire referral laboratory"
    else:
        title = (
            "Review location"
            if available and laboratory.needs_review
            else "Edit referral laboratory"
        )
        submit_label = "Save changes"
    list_url = reverse(LIST, query=return_list_params(request, StatusFilter))
    params = request.GET.get("list", "")
    cancel_url = _record_url(DETAIL, params, pk) if laboratory else list_url
    data = request.POST if request.method == "POST" else None
    if laboratory:
        # Keep the fields from an earlier full editor visible if its location changed meanwhile.
        had_details = data is not None and any(
            key in data for key in ("name", "address", "is_active")
        )
        show_details = not retirement_only or had_details
        form = LaboratoryEditForm(data, laboratory=laboratory, retirement_only=not show_details)
    else:
        form = LaboratoryForm(data)
        form.show_locations(locations)
    stale = False
    no_submit = not available and (laboratory is None or not laboratory.is_active)
    if data is not None:
        valid = form.is_valid()
        if laboratory:
            stale = form.cleaned_data.get("evidence") != form.revision_of(laboratory)
            if stale:
                form.add_error(None, directory.STALE)
            elif retirement_only and show_details:
                form.add_error(None, "Retirement is the only change available.")
                no_submit = True
        if valid and not stale and not no_submit:
            fields = dict(form.cleaned_data)
            try:
                if laboratory:
                    _, revision, place_revision = fields.pop("evidence")
                    if retirement_only:
                        fields.update(
                            name=laboratory.name, address=laboratory.address, is_active=False
                        )
                    saved = directory.update_laboratory(
                        actor=request.user,
                        laboratory_id=pk,
                        expected_revision=revision,
                        location_revision_id=place_revision,
                        **fields,
                    )
                else:
                    saved = directory.create_laboratory(actor=request.user, **fields)
            except ValidationError as error:
                _errors(form, error)
                current, locations, roles = _editor(request, pk)
                if laboratory:
                    stale = form.revision_of(current) != form.revision_of(laboratory)
                    laboratory = current
                    available = _location_available(laboratory)
                else:
                    form.show_locations(locations)
                    available = bool(locations)
                    no_submit = not available
            else:
                messages.success(
                    request,
                    "Referral laboratory changes recorded." if pk else "Referral laboratory added.",
                )
                return redirect(_record_url(DETAIL, params, saved.pk))

    crumbs = [(TITLE, list_url)]
    if laboratory:
        crumbs.append((laboratory.name, cancel_url))
    return render(
        request,
        "referrals/directory_form.html",
        {
            **roles,
            "page_title": title,
            "crumbs": [*crumbs, (title, None)],
            "form": form,
            "cancel_url": cancel_url,
            "submit_label": submit_label,
            "laboratory": laboratory,
            "location_available": available,
            "retirement_only": retirement_only,
            "no_submit": no_submit or stale,
            "stale": stale,
        },
    )
