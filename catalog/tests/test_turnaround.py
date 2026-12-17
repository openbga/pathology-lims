"""The working days and the turnaround targets (catalog.turnaround, catalog.turnaround_views):
who may change them, what each change records, the refusals, the database rules (migration 0007),
and the Turnaround targets page and its forms. Synthetic data only."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse

from catalog.models import TurnaroundTarget, WorkingCalendar
from catalog.tests.conftest import KEEPERS, READ_ONLY
from catalog.turnaround import create_target, save_calendar, update_target
from catalog.turnaround_forms import parse_holidays
from core.models import AuditEvent

pytestmark = pytest.mark.django_db

NO_DUE_DATES = "Cases have due dates once the working days are set"
WEEK = ["monday", "tuesday", "wednesday", "thursday", "friday"]


def first_calendar(actor, **changes):
    values = {"weekdays": WEEK, "holidays": [("2027-01-01", "New Year's Day")]}
    values.update(changes)
    return save_calendar(actor=actor, expected_revision=0, reason="", **values)


def target(actor, surgical, priority, days=2, starts_from="received", reason=""):
    return create_target(
        actor=actor,
        case_type=surgical,
        priority=priority,
        working_days=days,
        starts_from=starts_from,
        reason=reason,
    )


# --- The working days ----------------------------------------------------------------------------


def test_the_first_save_sets_the_week_and_holidays_and_is_recorded(keeper):
    calendar = first_calendar(keeper, holidays=[("2027-12-25", "Closure"), ("2027-01-01", "Year")])
    assert calendar.weekdays() == frozenset(range(5))
    assert calendar.holidays == [
        {"date": "2027-01-01", "name": "Year"},
        {"date": "2027-12-25", "name": "Closure"},
    ]
    event = AuditEvent.objects.get(object_type="catalog.workingcalendar")
    assert event.actor == keeper and not event.before and event.after["friday"] is True


def test_a_change_needs_a_reason_the_current_revision_and_a_difference(keeper):
    first_calendar(keeper)
    with pytest.raises(ValidationError, match="reason is required"):
        save_calendar(actor=keeper, expected_revision=1, reason="", weekdays=WEEK, holidays=[])
    with pytest.raises(ValidationError, match="working days changed"):
        save_calendar(actor=keeper, expected_revision=0, reason="x", weekdays=WEEK, holidays=[])
    with pytest.raises(ValidationError, match="Change at least one detail"):
        save_calendar(
            actor=keeper,
            expected_revision=1,
            reason="Same",
            weekdays=WEEK,
            holidays=[("2027-01-01", "New Year's Day")],
        )
    saved = save_calendar(
        actor=keeper,
        expected_revision=1,
        reason="Saturday mornings now worked",
        weekdays=[*WEEK, "saturday"],
        holidays=[],
    )
    assert saved.revision == 2 and saved.saturday and saved.holidays == []
    # Audit event ids are random (uuid4): the change is the event that has a before.
    event = (
        AuditEvent.objects.filter(object_type="catalog.workingcalendar").exclude(before={}).get()
    )
    assert event.reason == "Saturday mornings now worked"
    assert event.before["saturday"] is False and event.after["saturday"] is True


@pytest.mark.parametrize(
    "weekdays,holidays,message",
    [
        ([], [], "at least one working day"),
        (["someday"], [], "days of the week"),
        (WEEK, [("2027-02-30", "Never")], "YYYY-MM-DD"),
        (WEEK, [("2027-01-01", "  ")], "Name the holiday"),
        (WEEK, [("2027-01-01", "A"), ("2027-01-01", "B")], "listed twice"),
        (WEEK, [("2027-01-01", "x" * 81)], "80 characters"),
        (WEEK, "2027-01-01", "list of holidays"),
    ],
)
def test_the_calendar_refuses_what_it_cannot_count(keeper, weekdays, holidays, message):
    with pytest.raises(ValidationError, match=message):
        first_calendar(keeper, weekdays=weekdays, holidays=holidays)
    assert not WorkingCalendar.objects.exists()


@pytest.mark.parametrize("role", READ_ONLY)
def test_only_keepers_change_the_calendar_and_targets(make_user, surgical, priorities, role):
    user = make_user(f"no-{role}", role)
    with pytest.raises(PermissionDenied):
        first_calendar(user)
    with pytest.raises(PermissionDenied):
        target(user, surgical, priorities["routine"])


def test_the_form_reads_holidays_line_by_line():
    assert parse_holidays("2027-01-01 New Year's Day\n\n  2027-12-24   Closure  ") == [
        (datetime.date(2027, 1, 1), "New Year's Day"),
        (datetime.date(2027, 12, 24), "Closure"),
    ]
    with pytest.raises(ValidationError) as refused:
        parse_holidays("2027-01-01\nfirst of May\n2027-01-01 Again")
    assert refused.value.messages == [
        "Line 1: add the holiday's name after the date.",
        "Line 2: start with the date as YYYY-MM-DD.",
    ]


# --- Targets -------------------------------------------------------------------------------------


def test_a_target_is_added_changed_and_retired_with_its_history(keeper, surgical, priorities):
    added = target(keeper, surgical, priorities["routine"], days=2)
    with pytest.raises(ValidationError, match="reason is required"):
        update_target(
            actor=keeper, target_id=added.pk, expected_revision=1, reason="", working_days=3
        )
    changed = update_target(
        actor=keeper,
        target_id=added.pk,
        expected_revision=1,
        reason="Agreed with the clinics",
        working_days=3,
        starts_from="collected",
    )
    assert (changed.working_days, changed.starts_from, changed.revision) == (3, "collected", 2)
    with pytest.raises(ValidationError, match="target changed"):
        update_target(
            actor=keeper, target_id=added.pk, expected_revision=1, reason="x", working_days=4
        )
    with pytest.raises(ValidationError, match="Change at least one detail"):
        update_target(
            actor=keeper, target_id=added.pk, expected_revision=2, reason="x", working_days=3
        )
    retired = update_target(
        actor=keeper, target_id=added.pk, expected_revision=2, reason="Merged", is_active=False
    )
    assert not retired.is_active
    actions = list(
        AuditEvent.objects.filter(object_type="catalog.turnaroundtarget").values_list(
            "action", flat=True
        )
    )
    assert actions == [
        "turnaroundtarget.created",
        "turnaroundtarget.updated",
        "turnaroundtarget.updated",
    ]


def test_one_active_target_per_case_type_and_priority(keeper, surgical, priorities):
    first = target(keeper, surgical, priorities["routine"])
    with pytest.raises(ValidationError, match="already covers"):
        target(keeper, surgical, priorities["routine"], days=5)
    target(keeper, surgical, priorities["rush"], days=1)
    update_target(
        actor=keeper, target_id=first.pk, expected_revision=1, reason="Replaced", is_active=False
    )
    second = target(keeper, surgical, priorities["routine"], days=5)
    with pytest.raises(ValidationError, match="already covers"):
        update_target(
            actor=keeper, target_id=first.pk, expected_revision=2, reason="Back", is_active=True
        )
    assert second.is_active


@pytest.mark.parametrize(
    "changes,message",
    [
        ({"working_days": 0}, "1 to 90|greater than or equal to 1"),
        ({"working_days": 91}, "1 to 90|less than or equal to 90"),
        ({"working_days": "2"}, "whole number"),
        ({"starts_from": "signed"}, "receipt or collection"),
    ],
)
def test_a_target_refuses_what_it_cannot_count(keeper, surgical, priorities, changes, message):
    values = {"days": 2, "starts_from": "received"}
    if "working_days" in changes:
        values["days"] = changes["working_days"]
    if "starts_from" in changes:
        values["starts_from"] = changes["starts_from"]
    with pytest.raises(ValidationError, match=message):
        target(keeper, surgical, priorities["routine"], **values)


def test_a_retired_case_type_or_priority_takes_no_target(keeper, surgical, priorities):
    from catalog.services import update_priority

    kept = target(keeper, surgical, priorities["rush"])
    update_target(
        actor=keeper, target_id=kept.pk, expected_revision=1, reason="Paused", is_active=False
    )
    update_priority(
        actor=keeper,
        priority_id=priorities["rush"].pk,
        expected_revision=1,
        reason="No longer offered",
        is_active=False,
    )
    with pytest.raises(ValidationError, match="active one"):
        target(keeper, surgical, priorities["rush"])
    with pytest.raises(ValidationError, match="retired, so it cannot be active"):
        update_target(
            actor=keeper, target_id=kept.pk, expected_revision=2, reason="Back", is_active=True
        )


def test_the_database_keeps_targets_and_the_calendar(keeper, surgical, priorities):
    added = target(keeper, surgical, priorities["routine"])
    first_calendar(keeper)
    with pytest.raises(IntegrityError, match="retired, never deleted"), transaction.atomic():
        TurnaroundTarget.objects.filter(pk=added.pk).delete()
    with pytest.raises(IntegrityError, match="retired, never deleted"), transaction.atomic():
        WorkingCalendar.objects.all().delete()
    with pytest.raises(IntegrityError, match="keeps its case type"), transaction.atomic():
        TurnaroundTarget.objects.filter(pk=added.pk).update(priority=priorities["stat"])
    with pytest.raises(IntegrityError), transaction.atomic():
        WorkingCalendar.objects.create(id=2, monday=True)


# --- The page and its forms --------------------------------------------------------------------


@pytest.mark.parametrize("role", KEEPERS + READ_ONLY)
def test_every_staff_role_reads_the_page_and_keepers_alone_see_its_actions(
    client, make_user, keeper, surgical, priorities, role
):
    first_calendar(keeper)
    target(keeper, surgical, priorities["routine"])
    client.force_login(make_user(f"page-{role}", role))
    response = client.get(reverse("catalog:turnaround"))
    assert response.status_code == 200
    body = response.content.decode()
    assert "Monday, Tuesday, Wednesday, Thursday, Friday" in body
    assert "New Year&#x27;s Day" in body and "Surgical pathology" in body
    assert "Target added: Surgical pathology, Routine" in body
    keeps = role in KEEPERS
    assert (reverse("catalog:turnaround-target-create") in body) == keeps
    assert (reverse("catalog:working-days-edit") in body) == keeps
    for url in (
        reverse("catalog:working-days-edit"),
        reverse("catalog:turnaround-target-create"),
        reverse("catalog:turnaround-target-edit", args=[TurnaroundTarget.objects.get().pk]),
    ):
        assert (client.get(url).status_code == 200) == keeps, url


def test_the_page_says_no_due_dates_until_both_are_set(client, keeper, surgical, priorities):
    client.force_login(keeper)
    assert NO_DUE_DATES in client.get(reverse("catalog:turnaround")).content.decode()
    first_calendar(keeper)
    assert NO_DUE_DATES in client.get(reverse("catalog:turnaround")).content.decode()
    target(keeper, surgical, priorities["routine"])
    assert NO_DUE_DATES not in client.get(reverse("catalog:turnaround")).content.decode()


def test_the_forms_save_through_the_services(client, keeper, surgical, priorities):
    client.force_login(keeper)
    url = reverse("catalog:working-days-edit")
    form = client.get(url).context["form"]
    assert "reason" not in form.fields  # the first save has nothing to give a reason for
    response = client.post(
        url,
        {
            "expected_revision": "0",
            "weekdays": ["monday", "friday"],
            "holidays": "2027-01-01 New Year's Day\n2027-13-01 Nonsense",
        },
    )
    assert response.status_code == 200
    assert "Line 2: start with the date as YYYY-MM-DD." in response.content.decode()
    response = client.post(
        url,
        {"expected_revision": "0", "weekdays": ["monday", "friday"], "holidays": "2027-01-01 Y"},
    )
    assert response.status_code == 302
    assert WorkingCalendar.objects.get().weekdays_names() == ["monday", "friday"]
    assert client.get(url).context["form"].fields["reason"].required
    response = client.post(
        reverse("catalog:turnaround-target-create"),
        {
            "case_type": surgical.pk,
            "priority": priorities["routine"].pk,
            "working_days": "2",
            "starts_from": "received",
        },
    )
    assert response.status_code == 302
    added = TurnaroundTarget.objects.get()
    edit = reverse("catalog:turnaround-target-edit", args=[added.pk])
    response = client.post(
        edit,
        {
            "expected_revision": "1",
            "working_days": "3",
            "starts_from": "received",
            "is_active": "on",
            "reason": "Longer for the new stains",
        },
    )
    assert response.status_code == 302
    response = client.post(
        edit,
        {
            "expected_revision": "1",
            "working_days": "4",
            "starts_from": "received",
            "is_active": "on",
            "reason": "Stale",
        },
    )
    assert "This target changed" in response.content.decode()
    added.refresh_from_db()
    assert added.working_days == 3
