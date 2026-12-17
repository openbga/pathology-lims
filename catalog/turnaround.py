"""Changes to the laboratory's working calendar and its turnaround targets (catalog.models).

Who: the reference lists' keepers (catalog.permissions), checked again on the account as the
change holds it. How: as catalog.services changes a reference list. The change holds the acting
account, then locks the row it writes (the calendar's one row, or the target), rechecks the
revision the form was drawn with, refuses a save that changes nothing and records an attributed
audit event with its reason in the same transaction. The calendar's first save inserts its one
row; a concurrent first save meets the row's key and is told the calendar changed meanwhile.

A new target holds its case type and priority FOR SHARE (catalog.services, the callers' order), so
neither is retired under it unseen; a target is never moved to another case type or priority
(migration 0007), and is retired rather than deleted. One active target covers each case type and
priority (the model's constraint, refused with its message). Due dates are read from these rows
as they stand (cases.turnaround); nothing about a case is stored.
"""

import datetime

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.audit import record_event, snapshot

from .models import (
    HOLIDAYS_MAX,
    WEEKDAYS,
    CaseType,
    Priority,
    StartsFrom,
    TurnaroundTarget,
    WorkingCalendar,
)
from .services import (
    NO_CHANGE,
    _expected_revision,
    _flag,
    _held_keeper,
    _optional_reason,
    _reason,
    _save_unique,
    _text,
    _whole,
)

CALENDAR_CHANGED = "The working days changed. Reload and review them."
TARGET_CHANGED = "This target changed. Reload and review the current record."
HOLIDAY_NAME_MAX = 80
CALENDAR_ACTION = "workingcalendar.updated"


def holiday_list(value):
    """`value` as stored: a list of {"date": "YYYY-MM-DD", "name": text} in date order, one per
    date, each name 1 to HOLIDAY_NAME_MAX characters without the spaces around it. Takes the
    stored form or (date, name) pairs; refuses anything else as a validation error."""
    if not isinstance(value, (list, tuple)):
        raise ValidationError({"holidays": "Give a list of holidays."})
    if len(value) > HOLIDAYS_MAX:
        raise ValidationError({"holidays": f"List at most {HOLIDAYS_MAX} holidays."})
    seen = {}
    for item in value:
        if isinstance(item, dict):
            day, name = item.get("date"), item.get("name")
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            day, name = item
        else:
            raise ValidationError({"holidays": "Give each holiday a date and a name."})
        if isinstance(day, str):
            try:
                day = datetime.date.fromisoformat(day)
            except ValueError:
                raise ValidationError({"holidays": "Give each date as YYYY-MM-DD."}) from None
        if not isinstance(day, datetime.date) or isinstance(day, datetime.datetime):
            raise ValidationError({"holidays": "Give each date as YYYY-MM-DD."})
        name = _text("holidays", name).strip()
        if not name:
            raise ValidationError({"holidays": f"Name the holiday of {day.isoformat()}."})
        if len(name) > HOLIDAY_NAME_MAX:
            raise ValidationError(
                {
                    "holidays": f"Keep each name to {HOLIDAY_NAME_MAX} characters "
                    f"({day.isoformat()})."
                }
            )
        if day in seen:
            raise ValidationError({"holidays": f"{day.isoformat()} is listed twice."})
        seen[day] = name
    return [{"date": day.isoformat(), "name": seen[day]} for day in sorted(seen)]


@transaction.atomic
def save_calendar(*, actor, expected_revision, reason, weekdays, holidays):
    """Set the working days of the week (`weekdays`: names from WEEKDAYS) and the holidays
    (holiday_list). `expected_revision` is the revision the form showed, 0 before the first save.
    The first save needs no reason; a change needs one."""
    actor = _held_keeper(actor)
    if not _whole(expected_revision) or expected_revision < 0:
        raise ValidationError(CALENDAR_CHANGED)
    if not isinstance(weekdays, (list, tuple, set, frozenset)) or not all(
        isinstance(day, str) and day in WEEKDAYS for day in weekdays
    ):
        raise ValidationError({"weekdays": "Choose days of the week from the list."})
    holidays = holiday_list(holidays)
    current = WorkingCalendar.objects.select_for_update().filter(pk=1).first()
    if (current.revision if current else 0) != expected_revision:
        raise ValidationError(CALENDAR_CHANGED)
    calendar = current or WorkingCalendar(pk=1)
    before = snapshot(current) if current else None
    reason = _reason(reason) if current else _optional_reason(reason)
    for day in WEEKDAYS:
        setattr(calendar, day, day in weekdays)
    calendar.holidays = holidays
    if not calendar.weekdays():
        raise ValidationError({"weekdays": "Choose at least one working day of the week."})
    if current is not None:
        if snapshot(calendar) == before:
            raise ValidationError(NO_CHANGE)
        calendar.revision += 1
    try:
        with transaction.atomic():
            calendar.save(force_insert=current is None)
    except IntegrityError:
        if current is not None:
            raise
        raise ValidationError(CALENDAR_CHANGED) from None  # another first save came first
    record_event(
        actor=actor,
        action=CALENDAR_ACTION,
        obj=calendar,
        before=before,
        after=snapshot(calendar),
        reason=reason,
    )
    return calendar


def _held(model, value, noun):
    """The active case type or priority `value` (an instance or its id), held FOR SHARE until the
    transaction ends, so it is not retired under the new target unseen."""
    from jobs.locks import share_lock

    pk = value.pk if isinstance(value, model) else value
    if not _whole(pk) or pk <= 0:
        raise ValidationError({noun: "Choose from the list."})
    share_lock(model, [pk])
    found = model.objects.filter(pk=pk).first()
    if found is None or not found.is_active:
        raise ValidationError({noun: "Choose an active one from the list."})
    return found


def _days(value):
    if not _whole(value):
        raise ValidationError({"working_days": "Give a whole number of working days."})
    return value


def _starts_from(value):
    if value not in StartsFrom.values:
        raise ValidationError({"starts_from": "Choose receipt or collection."})
    return value


@transaction.atomic
def create_target(*, actor, case_type, priority, working_days, starts_from, reason=""):
    actor = _held_keeper(actor)
    reason = _optional_reason(reason)
    case_type = _held(CaseType, case_type, "case_type")
    priority = _held(Priority, priority, "priority")
    target = TurnaroundTarget(
        case_type=case_type,
        priority=priority,
        working_days=_days(working_days),
        starts_from=_starts_from(starts_from),
    )
    target.full_clean(validate_constraints=False)
    target.validate_constraints()
    _save_unique(target)
    record_event(
        actor=actor,
        action="turnaroundtarget.created",
        obj=target,
        after=snapshot(target),
        reason=reason,
    )
    return target


@transaction.atomic
def update_target(*, actor, target_id, expected_revision, reason, **data):
    """Change a target's working days, its start or whether it is active. Its case type and
    priority never change."""
    actor = _held_keeper(actor)
    unknown = set(data) - {"working_days", "starts_from", "is_active"}
    if unknown:
        raise TypeError(f"Unexpected fields: {', '.join(sorted(unknown))}")
    pk = target_id.pk if isinstance(target_id, TurnaroundTarget) else target_id
    if not _whole(pk) or pk <= 0:
        raise ValidationError("Choose a target from the list.")
    expected_revision = _expected_revision(expected_revision)
    reason = _reason(reason)
    target = (
        TurnaroundTarget.objects.select_for_update(of=("self",))
        .select_related("case_type", "priority")
        .filter(pk=pk)
        .first()
    )
    if target is None or target.revision != expected_revision:
        raise ValidationError(TARGET_CHANGED)
    before = snapshot(target)
    if "working_days" in data:
        target.working_days = _days(data["working_days"])
    if "starts_from" in data:
        target.starts_from = _starts_from(data["starts_from"])
    if "is_active" in data:
        target.is_active = _flag(data["is_active"], "is_active")
    target.full_clean(validate_constraints=False)
    target.validate_constraints()
    if snapshot(target) == before:
        raise ValidationError(NO_CHANGE)
    if target.is_active and not before["is_active"]:
        # Made active again: its case type and priority are held FOR SHARE and must be active.
        try:
            _held(CaseType, target.case_type_id, "case_type")
            _held(Priority, target.priority_id, "priority")
        except ValidationError:
            raise ValidationError(
                {"is_active": "Its case type or priority is retired, so it cannot be active."}
            ) from None
    target.revision += 1
    _save_unique(target)
    record_event(
        actor=actor,
        action="turnaroundtarget.updated",
        obj=target,
        before=before,
        after=snapshot(target),
        reason=reason,
    )
    return target
