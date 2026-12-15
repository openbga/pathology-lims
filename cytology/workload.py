"""Change workload policy, assessments and declarations under the screening locks.

The first policy enables enforcement. Only new screenings consume capacity.
PostgreSQL checks the complete captured roster against the same rolling count
used by readers. Never estimate the number of slides from current material.
"""

from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actors
from accounts.models import User
from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY, require_capability, require_staff
from cases.days import day_start, laboratory_date
from core.audit import record_event
from core.concurrency import at_read_committed
from core.lab_profile import can_manage
from custody.material import valid_id

from .models import WorkloadDay, WorkloadLimit, WorkloadPolicy
from .parts import _text
from .permissions import can_record_workload, require_workload_recorder
from .workload_models import MONTHS_MAX, NOTE_MAX, REASON_MAX, SLIDE_MAX

_ERRORS = {
    "cytology_workload_time": (
        "time_order",
        "The server clock is behind the recorded work. Try again later.",
    ),
    "cytology_workload_zone": (
        "workload_zone",
        "The laboratory time zone changed. Ask an administrator to reconcile the workload dates.",
    ),
    "cytology_workload_unassessed": (
        "workload_unassessed",
        "Ask a cytology supervisor to set your limit in Workload limits before screening.",
    ),
    "cytology_workload_hours": (
        "workload_hours",
        "Enter today's hours in My workload before screening.",
    ),
    "cytology_workload_exceeded": (
        "workload_exceeded",
        "These slides would exceed your limit for the last 24 hours. Review My workload.",
    ),
}


def workload_error(constraint):
    """Translate named refusals from either route, leaving unrelated errors to the caller."""
    if constraint in _ERRORS:
        code, message = _ERRORS[constraint]
        raise ValidationError(message, code=code) from None


def _lock(actor_id, user_id):
    # The caller already holds the actors' access gates. A null subject
    # means an exclusive policy change, including first setup.
    with connection.cursor() as cursor:
        cursor.execute("SELECT cytology_hold_workload(%s, %s)", [actor_id, user_id])
    policy = WorkloadPolicy.objects.order_by("-sequence").first()
    if policy and policy.zone != settings.TIME_ZONE:
        workload_error("cytology_workload_zone")
    return policy


def hold_workload(user_id):
    """After hold_actor, before any choice, patient or case lock for a new screening."""
    if not connection.in_atomic_block:
        raise RuntimeError("Hold the screener's workload inside the screening transaction.")
    _lock(user_id, user_id)


def _actors(actor, user_id=None):
    if not at_read_committed():
        raise ValidationError("Workload changes require READ COMMITTED isolation.")
    if not valid_id(getattr(actor, "pk", None)):
        raise PermissionDenied
    users = [actor]
    if valid_id(user_id) and user_id != actor.pk:
        users.append(User(pk=user_id))
    people = {user.pk: user for user in hold_actors(users)}
    if actor.pk not in people:
        raise PermissionDenied
    return people[actor.pk], people.get(user_id) if valid_id(user_id) else None


def _positive(field, value, maximum):
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValidationError({field: f"Enter a whole number from 1 to {maximum}."})


def _date(field, value):
    with connection.cursor() as cursor:
        cursor.execute("SELECT statement_timestamp()")
        today = laboratory_date(cursor.fetchone()[0])
    if type(value) is not date or value > today:
        raise ValidationError({field: "Choose today or an earlier date."})
    try:
        length = day_start(value + timedelta(days=1)) - day_start(value)
    except OverflowError:
        length = timedelta()
    if length <= timedelta():
        raise ValidationError({field: "Choose a date that exists in the laboratory time zone."})
    return length


@sensitive_variables()
def _append(model, actor, previous, expected_revision, reason, **values):
    sequence = previous.sequence if previous else 0
    if type(expected_revision) is not int or expected_revision != sequence:
        raise ValidationError(
            "This record changed. Reload and review the latest entry.", code="stale"
        )
    reason = _text("reason", reason, REASON_MAX)
    if previous:
        if not reason:
            raise ValidationError({"reason": "Give a reason for this change."})
        if all(getattr(previous, field) == value for field, value in values.items()):
            raise ValidationError("Change at least one detail before saving.", code="unchanged")

    # The event and row identify one another at insertion. Leave the actual
    # values, including both free-text fields, in the protected history.
    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval(pg_get_serial_sequence(%s, 'id'))", [model._meta.db_table])
        pk = cursor.fetchone()[0]
    row = model(
        pk=pk,
        sequence=sequence + 1,
        previous=previous,
        recorded_by=actor,
        zone=settings.TIME_ZONE,
        reason=reason,
        **values,
    )
    row.audit_event = record_event(
        actor=actor,
        action=f"cytology.{model._meta.model_name}",
        obj=row,
        after={"sequence": row.sequence, "previous": row.previous_id},
    )
    try:
        row.save(force_insert=True)
    except IntegrityError as exc:
        workload_error(getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None))
        raise
    return row


@sensitive_variables()
@transaction.atomic
def save_policy(*, actor, maximum, review_months, expected_revision, reason=""):
    actor, _ = _actors(actor)
    if not can_manage(actor):
        raise PermissionDenied
    previous = _lock(actor.pk, None)
    _positive("maximum", maximum, SLIDE_MAX)
    _positive("review_months", review_months, MONTHS_MAX)
    return _append(
        WorkloadPolicy,
        actor,
        previous,
        expected_revision,
        reason,
        maximum=maximum,
        review_months=review_months,
    )


@sensitive_variables()
@transaction.atomic
def assess_limit(*, actor, user_id, limit, assessed_on, expected_revision, reason=""):
    actor, user = _actors(actor, user_id)
    require_staff(actor)
    require_capability(actor, SUPERVISE_CYTOLOGY_CAPABILITY)
    if user is None:
        raise ValidationError("Choose an active screener.")
    policy = _lock(actor.pk, user_id)
    require_capability(actor, SUPERVISE_CYTOLOGY_CAPABILITY)
    if not can_record_workload(user):
        raise ValidationError("Choose an active screener.")
    if policy is None:
        raise ValidationError("Ask an administrator to set the laboratory workload limits first.")
    _positive("limit", limit, policy.maximum)
    _date("assessed_on", assessed_on)
    previous = WorkloadLimit.objects.filter(user=user).order_by("-sequence").first()
    if previous and assessed_on < previous.assessed_on:
        raise ValidationError({"assessed_on": "Use the latest assessment date or a later date."})
    return _append(
        WorkloadLimit,
        actor,
        previous,
        expected_revision,
        reason,
        user_id=user_id,
        limit=limit,
        assessed_on=assessed_on,
    )


@sensitive_variables()
@transaction.atomic
def declare_day(*, actor, day, hours, expected_revision, note="", reason=""):
    actor, _ = _actors(actor)
    require_workload_recorder(actor)
    hold_workload(actor.pk)
    length = _date("day", day)
    if hours is not None and (
        not isinstance(hours, Decimal)
        or not hours.is_finite()
        or hours.as_tuple().exponent < -2
        # 36 seconds make one hundredth of an hour.
        or not 0 <= hours <= Decimal(length // timedelta(seconds=36)) / 100
    ):
        raise ValidationError(
            {"hours": "Enter hours from zero through the length of the day, to two decimal places."}
        )
    note = _text("note", note, NOTE_MAX)
    previous = WorkloadDay.objects.filter(user=actor, day=day).order_by("-sequence").first()
    if previous is None and hours is None and not note:
        raise ValidationError("Enter hours, a note or both.")
    return _append(
        WorkloadDay,
        actor,
        previous,
        expected_revision,
        reason,
        user_id=actor.pk,
        day=day,
        hours=hours,
        note=note,
    )
