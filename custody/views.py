"""Staff pages for current location and the recorded custody of one item."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods

from cases.models import Case
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response, return_list_params
from core.models import AccessKind
from referrals.guards import OUT, RETURN_FIRST
from stations.models import Kind

from . import evidence, selectors, services
from .forms import CorrectionForm, HandoverForm, LocationEditForm, LocationFilter, LocationForm
from .material import valid_id
from .permissions import can_handover, require_handover, require_manager

LOCATION_LIST = "custody:location-list"
LOCATION_COLUMNS = {"name": "name", "code": "code", "kind": "kind", "is_active": "is_active"}


def _errors(form, error):
    if hasattr(error, "message_dict"):
        for name, errors in error.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, error)


def _history(reader, scope):
    try:
        return selectors.history(reader, **scope)
    except Case.DoesNotExist:
        raise Http404 from None


def _item_context(page):
    item = page.row.item
    scope = (page.case_id, item.kind, item.pk)
    return {
        "number": page.number,
        "row": page.row,
        "out": page.row.status == OUT,
        "closed": page.closed,
        "is_demonstration": page.is_demonstration,
        "case_url": reverse("cases:detail", args=[page.case_id]),
        "history_url": reverse("custody:history", args=scope),
    }


@transaction.non_atomic_requests
@login_required
@require_GET
def history(request, case_id, kind, item_id):
    with one_reading():
        reader = reading_account(request)
        page = _history(reader, {"case_id": case_id, "kind": kind, "item_id": item_id})
        roles = menu_reading(request, reader)
        may_record = can_handover(reader, kind)
    access.note(
        request, AccessKind.HISTORY, target=Case(pk=page.case_id), patient_id=page.patient_id
    )
    return render(
        request,
        "custody/history.html",
        {
            **_item_context(page),
            **roles,
            "page_title": "Custody history",
            "events": page.events,
            "may_record": may_record,
            "can_move": bool(page.token and page.locations),
            "can_correct": bool(page.correction_token),
        },
    )


@transaction.non_atomic_requests
@sensitive_post_parameters()
@login_required
@require_http_methods(["GET", "POST"])
def record_handling(request, case_id, kind, item_id, *, correction=False):
    if kind not in (Kind.PART, Kind.BLOCK, Kind.SLIDE):
        raise Http404
    scope = {"case_id": case_id, "kind": kind, "item_id": item_id}
    form_type = CorrectionForm if correction else HandoverForm
    form = None
    problem = ""
    if request.method == "POST":
        require_handover(request.user, kind)
        form = form_type(request.POST)
        if form.is_valid():
            try:
                services.handover(
                    actor=request.user, **scope, correction=correction, **form.submission()
                )
            except Case.DoesNotExist:
                raise Http404 from None
            except ValidationError as error:
                if error.messages in ([evidence.STALE], [evidence.INVALID]):
                    form = None
                    problem = error.messages[0]
                else:
                    _errors(form, error)
            else:
                messages.success(
                    request, "Correction recorded." if correction else "Handling recorded."
                )
                return redirect("custody:history", **scope)

    with one_reading():
        reader = reading_account(request)
        page = _history(reader, scope)
        require_handover(reader, kind)
        roles = menu_reading(request, reader)
    if page.closed:
        blocked = "This case is closed. Custody history is read-only."
    elif page.row.status == OUT:
        blocked = RETURN_FIRST
    elif page.row.status:
        blocked = "Handling cannot be recorded for this item."
    elif correction and not page.correction_token:
        blocked = (
            "The last handling entry cannot be corrected here."
            if page.row.action
            else "There is no handling to correct."
        )
    elif not correction and not page.locations:
        blocked = (
            "A supervisor needs to add or reactivate a location before you can record handling."
        )
    else:
        blocked = ""
        if form is None:
            token = page.correction_token if correction else page.token
            initial = {"token": token}
            if correction:
                initial["destination_id"] = page.row.location.pk if page.row.location else 0
            form = form_type(initial=initial)
        form.show_locations(
            page.locations, keep=page.row.location if correction else None, received=page.received
        )
    access.note(
        request, AccessKind.RECORD, target=Case(pk=page.case_id), patient_id=page.patient_id
    )
    return render(
        request,
        "custody/handling_form.html",
        {
            **_item_context(page),
            **roles,
            "page_title": "Correct handling" if correction else "Record handling",
            "submit_label": "Record correction" if correction else "Record handling",
            "correction": correction,
            "form": form if not blocked else None,
            "problem": problem,
            "blocked": blocked,
        },
    )


@transaction.non_atomic_requests
@login_required
@require_GET
def location_list(request):
    with one_reading():
        reader = reading_account(request)
        return list_response(
            request,
            queryset=selectors.locations(reader),
            columns=LOCATION_COLUMNS,
            default_sort="name",
            form_class=LocationFilter,
            search_fields=("code", "name"),
            filter_fields={"kind": "kind"},
            template="custody/location_list.html",
            title="Locations",
            inline=("kind", "active"),
            placeholder="Search by name or code",
            extra={
                "create_url": reverse("custody:location-create"),
                **menu_reading(request, reader),
            },
        )


def _location(reader, pk):
    locations = selectors.locations(reader)
    if pk is None:
        return None
    if not valid_id(pk):
        raise Http404
    return get_object_or_404(locations, pk=pk)


@transaction.non_atomic_requests
@sensitive_post_parameters()
@login_required
@require_http_methods(["GET", "POST"])
def location_form(request, pk=None):
    form_type = LocationForm if pk is None else LocationEditForm
    form = None
    params = return_list_params(request, LocationFilter)
    list_url = reverse(LOCATION_LIST, query=params)
    if request.method == "POST":
        require_manager(request.user)
        form = form_type(request.POST)
        if form.is_valid():
            try:
                if pk is None:
                    services.create_location(actor=request.user, **form.cleaned_data)
                elif valid_id(pk):
                    services.update_location(
                        actor=request.user, location_id=pk, **form.cleaned_data
                    )
                else:
                    raise Http404
            except ValidationError as error:
                _errors(form, error)
            else:
                messages.success(
                    request, "Location added." if pk is None else "Location changes recorded."
                )
                return redirect(list_url)

    with one_reading():
        reader = reading_account(request)
        place = _location(reader, pk)
        roles = menu_reading(request, reader)
    stale = False
    if place is None:
        title = "New location"
        initial = None
    else:
        title = "Edit location"
        initial = {
            "expected_revision": place.revision,
            "name": place.name,
            "kind": place.kind,
            "is_active": place.is_active,
        }
        if form and form.cleaned_data.get("expected_revision") not in (None, place.revision):
            stale = True
    return render(
        request,
        "custody/location_form.html",
        {
            **roles,
            "page_title": title,
            "crumbs": [("Locations", list_url), (title, None)],
            "cancel_url": list_url,
            "submit_label": "Create location" if place is None else "Save changes",
            "form": form if form is not None else form_type(initial=initial),
            "place": place,
            "stale": stale,
        },
    )
