"""Staff pages for the laboratory's code systems: the list, a code system's page with its loads
and history, the forms that add and change one and load its concepts, and its concept list.
Every staff role reads; codes.permissions.KEEPER_ROLES change (codes.services checks again, on
the account as it holds it)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from accounts.roles import require_staff
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response, return_list_params
from core.models import AuditEvent

from . import services
from .forms import CodeSystemEditForm, CodeSystemForm, ConceptLoadForm, StatusFilter
from .models import CodeSystem
from .permissions import KEEPER_ROLES, can_keep_codes, require_code_keeper

TITLE = "Code systems"
CONTENTION = {"40P01", "40001"}  # deadlock_detected, serialization_failure
RETIRED_NOTICE = (
    "This code system is retired. Its concepts and loads are kept. Make it active again to load "
    "concepts."
)
LABELS = {
    "name": "Name",
    "address": "Canonical address",
    "licence_note": "Licence note",
    "version": "Version loaded",
    "is_active": "Active",
}
SYSTEM_COLUMNS = {
    "name": "name",
    "address": "address",
    "version": "version",
    "concepts": "active_concepts",
    "is_active": "is_active",
}
CONCEPT_COLUMNS = {
    "code": "code",
    "display": "display",
    "load": "load__sequence",
    "is_active": "is_active",
}


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _contention(form, exc):
    """A deadlock or serialization failure is answered like a stale form, keeping what was typed;
    any other database error is raised."""
    if getattr(exc.__cause__, "sqlstate", None) not in CONTENTION:
        raise exc
    form.add_error(None, services.CHANGED_MEANWHILE)


def _shown(name, value):
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return value if value not in (None, "") else "—"


def _history(system):
    """The code system's recorded changes, oldest first: additions, corrections and loads."""
    events = (
        AuditEvent.objects.filter(object_type="codes.codesystem", object_id=str(system.pk))
        .select_related("actor")
        .order_by("occurred_at", "pk")
    )
    entries = []
    for event in events:
        before, after = event.before or {}, event.after or {}
        changes = []
        if event.action == "codesystem.created":
            title = "Code system added"
        elif event.action == "codesystem.loaded":
            title = f"Concepts loaded (load {after.get('load')})"
            if before.get("version") != after.get("version"):
                changes = [
                    ("Version loaded", _shown("", before.get("version")), after.get("version"))
                ]
        else:
            title = "Code system changed"
            changes = [
                (label, _shown(name, before.get(name)), _shown(name, after.get(name)))
                for name, label in LABELS.items()
                if name in after and before.get(name) != after.get(name)
            ]
        entries.append(
            {
                "title": title,
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "changes": changes,
            }
        )
    return entries


def _with_counts(queryset):
    return queryset.annotate(
        active_concepts=Count("concepts", filter=Q(concepts__is_active=True)),
        retired_concepts=Count("concepts", filter=Q(concepts__is_active=False)),
    )


@login_required
def system_list(request):
    require_staff(request.user)
    keeper = can_keep_codes(request.user)
    return list_response(
        request,
        queryset=_with_counts(CodeSystem.objects.all()),
        columns=SYSTEM_COLUMNS,
        default_sort="name",
        form_class=StatusFilter,
        search_fields=("name", "address", "version"),
        template="codes/system_list.html",
        title=TITLE,
        placeholder="Name, address or version",
        inline=("active",),
        extra={
            "can_keep_codes": keeper,
            "create_url": reverse("codes:system-create") if keeper else None,
        },
    )


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def system_detail(request, pk):
    # One reading for the access check and the whole page: facts, loads and history agree.
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        roles = menu_reading(request, reader)
        system = get_object_or_404(_with_counts(CodeSystem.objects.all()), pk=pk)
        context = {
            "page_title": system.name,
            "object": system,
            "list_url": reverse(
                "codes:system-list", query=return_list_params(request, StatusFilter)
            ),
            "loads": list(system.loads.select_related("loaded_by").order_by("-sequence")),
            "can_keep_codes": bool(roles["user_roles"].intersection(KEEPER_ROLES)),
            "retired_notice": RETIRED_NOTICE,
            "history": _history(system),
            **roles,
        }
    return render(request, "codes/system_detail.html", context)


@login_required
def system_create(request):
    require_code_keeper(request.user)
    form = CodeSystemForm(request.POST if request.method == "POST" else None)
    list_url = reverse("codes:system-list")
    if request.method == "POST" and form.is_valid():
        try:
            system = services.create_code_system(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, f"{system.name} added. Load its concepts next.")
            return redirect("codes:system-detail", pk=system.pk)
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": "New code system",
            "submit_label": "Create code system",
            "form": form,
            "keep": "code-system-new",
            "crumbs": [(TITLE, list_url), ("New code system", None)],
            "cancel_url": list_url,
        },
    )


def _stale(form, system, message=services.CHANGED):
    """A form refused by its own checks, drawn before another change: say so first."""
    field = form.fields["expected_revision"]
    try:
        posted = field.clean(
            field.widget.value_from_datadict(form.data, form.files, "expected_revision")
        )
    except ValidationError:
        return
    current = CodeSystem.objects.filter(pk=system.pk).values_list("revision", flat=True).first()
    if posted != current:
        form.add_error(None, message)


@login_required
def system_edit(request, pk):
    require_code_keeper(request.user)
    system = get_object_or_404(CodeSystem, pk=pk)
    name = system.name  # a failed ModelForm validation copies the input onto the instance
    record_url = reverse("codes:system-detail", kwargs={"pk": system.pk})
    form = CodeSystemEditForm(
        request.POST if request.method == "POST" else None,
        instance=system,
        initial={"expected_revision": system.revision},
    )
    if request.method == "POST" and form.is_valid():
        try:
            services.update_code_system(
                actor=request.user, system_id=system.pk, **form.cleaned_data
            )
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, "Changes recorded with their reason.")
            return redirect(record_url)
    elif form.is_bound:
        _stale(form, system)
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": f"Edit {name}",
            "submit_label": "Save changes",
            "form": form,
            "object": system,
            "inactive_notice": RETIRED_NOTICE,
            "crumbs": [(TITLE, reverse("codes:system-list")), (name, record_url), ("Edit", None)],
            "cancel_url": record_url,
        },
    )


@login_required
def concept_load(request, pk):
    require_code_keeper(request.user)
    system = get_object_or_404(CodeSystem, pk=pk)
    record_url = reverse("codes:system-detail", kwargs={"pk": system.pk})
    posted = request.method == "POST"
    form = ConceptLoadForm(
        request.POST if posted else None,
        request.FILES if posted else None,
        initial={"expected_revision": system.revision, "version": system.version},
    )
    if posted and form.is_valid():
        data = form.cleaned_data
        try:
            load = services.load_concepts(
                actor=request.user,
                system_id=system.pk,
                expected_revision=data["expected_revision"],
                version=data["version"],
                read=data["file"],
                reason=data["reason"],
            )
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(
                request,
                f"Load {load.sequence} recorded: {load.added} added, {load.changed} changed, "
                f"{load.restored} restored, {load.retired} retired.",
            )
            return redirect(record_url)
    elif form.is_bound:
        _stale(form, system)
    return render(
        request,
        "codes/load_form.html",
        {
            "page_title": "Load concepts",
            "submit_label": "Load concepts",
            "form": form,
            "object": system,
            "retired_notice": RETIRED_NOTICE,
            "crumbs": [
                (TITLE, reverse("codes:system-list")),
                (system.name, record_url),
                ("Load concepts", None),
            ],
            "cancel_url": record_url,
        },
    )


@login_required
def concept_list(request, pk):
    require_staff(request.user)
    system = get_object_or_404(CodeSystem, pk=pk)
    return list_response(
        request,
        queryset=system.concepts.select_related("load"),
        columns=CONCEPT_COLUMNS,
        default_sort="code",
        form_class=StatusFilter,
        search_fields=("code", "display"),
        template="codes/concept_list.html",
        title=f"Concepts of {system.name}",
        placeholder="Code or display text",
        inline=("active",),
        extra={"system": system},
    )
