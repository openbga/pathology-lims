"""The Turnaround tab of Reference data: the laboratory's working days and holidays and its
turnaround targets, with the history of both (catalog.models; cases.turnaround works out due dates
from them). Every staff role reads the tab; the reference lists' keepers change it (catalog
.turnaround checks again, on the account as it holds it)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from accounts.roles import require_staff
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AuditEvent

from . import turnaround as service
from .models import WEEKDAYS, StartsFrom, TurnaroundTarget, WorkingCalendar
from .permissions import KEEPER_ROLES, require_catalog_keeper
from .turnaround_forms import TargetEditForm, TargetForm, WorkingDaysForm, holidays_text
from .views import SECTION, _contention, _errors

TITLE = "Turnaround targets"
CALENDAR_TYPE = WorkingCalendar._meta.label_lower
TARGET_TYPE = TurnaroundTarget._meta.label_lower


def weekdays_text(days):
    """Working days of the week as the page shows them: "Monday, Tuesday, Friday"; "None"."""
    return ", ".join(day.capitalize() for day in WEEKDAYS if day in days) or "None"


def _days_of(values):
    return [day for day in WEEKDAYS if (values or {}).get(day)]


def _holiday_changes(before, after):
    old = {item["date"]: item["name"] for item in (before or {}).get("holidays") or []}
    new = {item["date"]: item["name"] for item in (after or {}).get("holidays") or []}
    changes = []
    for day in sorted(set(old) | set(new)):
        if old.get(day) != new.get(day):
            changes.append(
                (f"Holiday {day}", old.get(day) or "Not a holiday", new.get(day) or "Removed")
            )
    return changes


def _starts(value):
    return StartsFrom(value).label if value in StartsFrom.values else (value or "")


def _target_changes(before, after):
    rows = (
        ("Working days", "working_days", str),
        ("Counted from", "starts_from", _starts),
        ("Active", "is_active", lambda value: "Yes" if value else "No"),
    )
    return [
        (label, shown(before.get(name)), shown(after.get(name)))
        for label, name, shown in rows
        if name in after and before.get(name) != after.get(name)
    ]


def _history(targets):
    """The calendar's and the targets' recorded changes, oldest first, as history entries."""
    names = {target.pk: target.name for target in targets}
    events = (
        AuditEvent.objects.filter(Q(object_type=CALENDAR_TYPE) | Q(object_type=TARGET_TYPE))
        .select_related("actor")
        .order_by("occurred_at", "pk")
    )
    entries = []
    for event in events:
        before, after = event.before or {}, event.after or {}
        detail = None
        if event.object_type == CALENDAR_TYPE:
            title = "Working days set" if not event.before else "Working days changed"
            changes = []
            if _days_of(before) != _days_of(after):
                changes.append(
                    (
                        "Working days of the week",
                        weekdays_text(_days_of(before)) if event.before else "Not set",
                        weekdays_text(_days_of(after)),
                    )
                )
            changes += _holiday_changes(before, after)
        else:
            name = names.get(int(event.object_id), "A target")
            created = event.action.endswith(".created")
            title = f"Target {'added' if created else 'changed'}: {name}"
            changes = [] if created else _target_changes(before, after)
            if created:
                days = after.get("working_days")
                detail = (
                    f"{days} working day{'s' if days != 1 else ''} from "
                    f"{_starts(after.get('starts_from')).lower()}"
                )
        entries.append(
            {
                "title": title,
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "changes": changes,
                "detail": detail,
            }
        )
    return entries


def _demonstration():
    from core import demo
    from core.models import Lab

    lab = Lab.objects.first()
    return lab is not None and demo.is_sealed(lab)


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def turnaround(request):
    """The working days, holidays and targets, and their history, as one reading has them."""
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        roles = menu_reading(request, reader)
        calendar = WorkingCalendar.objects.filter(pk=1).first()
        targets = list(
            TurnaroundTarget.objects.select_related("case_type", "priority").order_by(
                "-is_active", "case_type__name", "priority__position", "priority__name", "pk"
            )
        )
        context = {
            "page_title": TITLE,
            "section": SECTION,
            "calendar": calendar,
            "weekdays": weekdays_text(calendar.weekdays_names()) if calendar else "",
            "holidays": calendar.holidays if calendar else [],
            "targets": targets,
            "active_targets": sum(1 for target in targets if target.is_active),
            "can_keep_catalog": bool(roles["user_roles"].intersection(KEEPER_ROLES)),
            "history": _history(targets),
            # In the sealed demonstration (core.demo) the seed invented these values.
            "demonstration": _demonstration(),
            **roles,
        }
    return render(request, "catalog/turnaround.html", context)


def _crumbs(title):
    return [(SECTION, None), (TITLE, reverse("catalog:turnaround")), (title, None)]


@login_required
def working_days_edit(request):
    require_catalog_keeper(request.user)
    calendar = WorkingCalendar.objects.filter(pk=1).first()
    first = calendar is None
    initial = {
        "expected_revision": 0 if first else calendar.revision,
        "weekdays": [] if first else calendar.weekdays_names(),
        "holidays": "" if first else holidays_text(calendar.holidays),
    }
    form = WorkingDaysForm(
        request.POST if request.method == "POST" else None, initial=initial, first=first
    )
    back = reverse("catalog:turnaround")
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            service.save_calendar(
                actor=request.user,
                expected_revision=data["expected_revision"],
                reason=data.get("reason", ""),
                weekdays=data["weekdays"],
                holidays=data["holidays"],
            )
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, "Working days saved." if first else "Changes recorded.")
            return redirect(back)
    title = "Set the working days" if first else "Edit the working days"
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": title,
            "submit_label": "Save working days",
            "form": form,
            "keep": "working-days",
            "crumbs": _crumbs(title),
            "cancel_url": back,
        },
    )


@login_required
def target_create(request):
    require_catalog_keeper(request.user)
    form = TargetForm(request.POST if request.method == "POST" else None)
    back = reverse("catalog:turnaround")
    if request.method == "POST" and form.is_valid():
        try:
            target = service.create_target(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, f"Target added for {target.name}.")
            return redirect(back)
    title = "New turnaround target"
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": title,
            "submit_label": "Create target",
            "form": form,
            "keep": "turnaround-target-new",
            "crumbs": _crumbs(title),
            "cancel_url": back,
        },
    )


@login_required
def target_edit(request, pk):
    require_catalog_keeper(request.user)
    target = get_object_or_404(
        TurnaroundTarget.objects.select_related("case_type", "priority"), pk=pk
    )
    form = TargetEditForm(
        request.POST if request.method == "POST" else None,
        initial={
            "expected_revision": target.revision,
            "working_days": target.working_days,
            "starts_from": target.starts_from,
            "is_active": target.is_active,
        },
    )
    back = reverse("catalog:turnaround")
    if request.method == "POST" and form.is_valid():
        try:
            service.update_target(actor=request.user, target_id=target.pk, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, "Changes recorded with their reason.")
            return redirect(back)
    elif form.is_bound:
        current = TurnaroundTarget.objects.filter(pk=pk).values_list("revision", flat=True).first()
        posted = form.data.get("expected_revision")
        if posted not in (None, "", str(current)):
            form.add_error(None, service.TARGET_CHANGED)
    title = f"Edit the target for {target.name}"
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": title,
            "submit_label": "Save changes",
            "form": form,
            "object": target,
            "inactive_notice": "This target is retired: its cases have no due date.",
            "crumbs": _crumbs(target.name),
            "cancel_url": back,
        },
    )
