"""Keeping the laboratory's lists of reportable tumors, and recording how each queued case ended.

Who: supervisors keep the lists; the staff who read diagnoses work the queue
(reportable.permissions). Each is checked before anything is locked and again on the account as the
change holds it. Order: the acting account, then the list or the queue entry. Signing queues
reports by itself (reportable.queue). Each change writes its audit event in the same transaction.
"""

import datetime

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from cases.days import laboratory_date
from cases.selectors import readable_cases
from catalog.services import _expected_revision, _text
from codes.models import CODE_MAX, CodeSystem, Concept
from core.audit import record_event, snapshot
from external_systems.services import NO_CHANGE, _held, _id, _reason

from .models import (
    METHOD_MAX,
    REGISTRY_MAX,
    REGISTRY_TAKEN,
    SOURCE_MAX,
    VALUE_MAX,
    QueuedReport,
    ReportableList,
    ReportableRule,
    RuleKind,
    Status,
)
from .permissions import require_list_keeper, require_worker
from .queue import plain

RULES_AT_ONCE = 200
TEXT_MIN = 3
LIST_MISSING = "Choose a list of reportable tumors."
LIST_RETIRED = "This list is retired. Make it active again to add rules."
CHANGED = "This list changed. Reload it and review it before saving again."
RULE_MISSING = "Choose a rule of this list."
RULE_RETIRED = "This rule was retired already. Nothing was changed."
RULE_MEANWHILE = "Another change added one of these rules meanwhile. Review the list."
ENTRY_MISSING = "Choose a case from the queue."
NOT_WAITING = "This case is no longer waiting. Review its latest entry."
STILL_WAITING = "This case is still waiting to be reported."
LATER_REPORT = "A later report of this case was queued. Work on that entry instead."
FUTURE = "Give today's date or an earlier one."
BEFORE_SIGNING = "Give a date on or after the day this report was signed."


def _line(name, value, limit, missing):
    value = " ".join(_text(name, value).split())
    if not value or not value.isprintable():
        raise ValidationError({name: missing})
    if len(value) > limit:
        raise ValidationError({name: f"Keep this to {limit} characters."})
    return value


def _details(registry, source):
    return (
        _line(
            "registry", registry, REGISTRY_MAX, "Name the registry, without invisible characters."
        ),
        _line("source", source, SOURCE_MAX, "Say where the list comes from."),
    )


def _save_list(found):
    try:
        with transaction.atomic():
            found.save()
    except IntegrityError as exc:
        name = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if name != "reportable_list_active_registry":
            raise
        raise ValidationError({"registry": REGISTRY_TAKEN}) from exc


def _locked_list(list_id):
    # No key update: a signature that queues a report refers to the row and never waits here.
    found = (
        ReportableList.objects.select_for_update(no_key=True)
        .filter(pk=_id(list_id, LIST_MISSING))
        .first()
    )
    if found is None:
        raise ValidationError(LIST_MISSING)
    return found


@transaction.atomic
def create_list(*, actor, registry, source):
    """Add a list. It matches nothing until it has rules, and no report signed before them."""
    current = _held(actor, require_list_keeper)
    registry, source = _details(registry, source)
    found = ReportableList(registry=registry, source=source)
    _save_list(found)
    record_event(actor=current, action="reportable_list.created", obj=found, after=snapshot(found))
    return found


@transaction.atomic
def update_list(*, actor, list_id, expected_revision, registry, source, is_active, reason):
    """Correct a list, or retire or restore it. The cases it queued stay as they are."""
    current = _held(actor, require_list_keeper)
    registry, source = _details(registry, source)
    if not isinstance(is_active, bool):
        raise ValidationError({"is_active": "Give yes or no."})
    reason = _reason(reason)
    expected_revision = _expected_revision(expected_revision)
    found = _locked_list(list_id)
    if found.revision != expected_revision:
        raise ValidationError(CHANGED)
    before = snapshot(found)
    found.registry, found.source, found.is_active = registry, source, is_active
    if snapshot(found) == before:
        raise ValidationError(NO_CHANGE)
    found.revision += 1
    _save_list(found)
    record_event(
        actor=current,
        action="reportable_list.updated",
        obj=found,
        before=before,
        after=snapshot(found),
        reason=reason,
    )
    return found


def _values(kind, text):
    """The codes or texts of a form, one on each line, without repeats."""
    limit = VALUE_MAX if kind == RuleKind.TEXT else CODE_MAX
    values = {}
    for line in _text("values", text).splitlines():
        value = " ".join(line.split())
        if not value:
            continue
        if not value.isprintable():
            raise ValidationError({"values": "Remove the invisible characters."})
        if len(value) > limit:
            raise ValidationError({"values": f"Keep each line to {limit} characters."})
        if kind == RuleKind.TEXT and len(plain(value)) < TEXT_MIN:
            raise ValidationError({"values": f"Give at least {TEXT_MIN} characters on each line."})
        values.setdefault(value.lower() if kind == RuleKind.TEXT else value, value)
    if not values:
        raise ValidationError({"values": "Give at least one code or text."})
    if len(values) > RULES_AT_ONCE:
        raise ValidationError({"values": f"Add at most {RULES_AT_ONCE} rules at once."})
    return list(values.values())


def _named(values):
    shown = ", ".join(values[:5])
    return f"{shown} and {len(values) - 5} more" if len(values) > 5 else shown


def _known(kind, system, values):
    """Refuse a code the code system does not hold: it could never match."""
    concepts = Concept.objects.filter(system=system)
    if kind == RuleKind.CODE:
        held = set(concepts.filter(code__in=values).values_list("code", flat=True))
        missing = [value for value in values if value not in held]
    else:
        missing = [v for v in values if not concepts.filter(code__startswith=v).exists()]
    if missing:
        raise ValidationError({"values": f"{system.name} has no such code: {_named(missing)}."})


@transaction.atomic
def add_rules(*, actor, list_id, kind, system_id, values):
    """Add one rule for each line of `values`. Reports signed from now on are matched with them."""
    current = _held(actor, require_list_keeper)
    if kind not in RuleKind.values:
        raise ValidationError({"kind": "Choose what the rules match."})
    system = None
    if kind == RuleKind.TEXT:
        if system_id is not None:
            raise ValidationError({"system": "Leave the code system empty for text."})
    elif system_id is not None:
        found = CodeSystem.objects.filter(pk=_id(system_id, {"system": "Choose a code system."}))
        system = found.first()
    if system is None and kind != RuleKind.TEXT:
        raise ValidationError({"system": "Choose the code system of these codes."})
    values = _values(kind, values)
    if system is not None:
        _known(kind, system, values)
    parent = _locked_list(list_id)
    if not parent.is_active:
        raise ValidationError(LIST_RETIRED)
    active = ReportableRule.objects.filter(list=parent, kind=kind, system=system, is_active=True)
    if kind == RuleKind.TEXT:
        held = {value.lower() for value in active.values_list("value", flat=True)}
        twice = [value for value in values if value.lower() in held]
    else:
        held = set(active.values_list("value", flat=True))
        twice = [value for value in values if value in held]
    if twice:
        raise ValidationError({"values": f"The list already has: {_named(twice)}."})
    try:
        with transaction.atomic():
            rules = ReportableRule.objects.bulk_create(
                ReportableRule(list=parent, kind=kind, system=system, value=value)
                for value in values
            )
    except IntegrityError as exc:
        name = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if name not in ("reportable_rule_code_once", "reportable_rule_text_once"):
            raise
        raise ValidationError(RULE_MEANWHILE) from exc
    record_event(
        actor=current,
        action="reportable_list.rules_added",
        obj=parent,
        after={
            "kind": kind,
            "system": system.pk if system else None,
            "rules": {str(rule.pk): rule.value for rule in rules},
        },
    )
    return rules


@transaction.atomic
def retire_rule(*, actor, rule_id, reason):
    """Stop matching a rule. The cases it queued stay as they are."""
    current = _held(actor, require_list_keeper)
    reason = _reason(reason)
    rule_id = _id(rule_id, RULE_MISSING)
    list_id = ReportableRule.objects.filter(pk=rule_id).values_list("list_id", flat=True).first()
    if list_id is None:
        raise ValidationError(RULE_MISSING)
    parent = _locked_list(list_id)
    rule = ReportableRule.objects.get(pk=rule_id)
    if not rule.is_active:
        raise ValidationError(RULE_RETIRED)
    rule.is_active = False
    rule.save(update_fields=["is_active"])
    record_event(
        actor=current,
        action="reportable_list.rule_retired",
        obj=parent,
        before={"rule": rule.pk, "kind": rule.kind, "value": rule.value},
        reason=reason,
    )
    return rule


def _entry(current, entry_id):
    """The queue entry, locked: a signature that queues a later report of the case waits."""
    entry = (
        QueuedReport.objects.select_for_update(of=("self",))
        .select_related("version")
        .filter(pk=_id(entry_id, ENTRY_MISSING), case__in=readable_cases(current))
        .first()
    )
    if entry is None:
        raise ValidationError(ENTRY_MISSING)
    return entry


def _settle(current, entry, action, *, reason="", **values):
    """Write what happened to the entry, with its audit event."""
    before = {"status": entry.status}
    for name, value in values.items():
        setattr(entry, name, value)
    entry.save(update_fields=["reason", *values])
    after = {name: values[name] for name in ("status", "reported_on", "method") if values.get(name)}
    if "reported_on" in after:
        after["reported_on"] = after["reported_on"].isoformat()
    record_event(actor=current, action=action, obj=entry, before=before, after=after, reason=reason)
    return entry


def refusal(entry):
    """Why an outcome recorded for the entry cannot be taken back as it now stands, or None."""
    later = QueuedReport.objects.filter(
        list_id=entry.list_id, case_id=entry.case_id, pk__gt=entry.pk
    )
    if later.exists():
        return LATER_REPORT
    return STILL_WAITING if entry.status == Status.WAITING else None


@transaction.atomic
def record_reported(*, actor, entry_id, reported_on, method):
    """The case was reported to the registry on this date, and how."""
    current = _held(actor, require_worker)
    method = _line("method", method, METHOD_MAX, "Say how the case was reported.")
    if not isinstance(reported_on, datetime.date) or isinstance(reported_on, datetime.datetime):
        raise ValidationError({"reported_on": "Give the date it was reported."})
    entry = _entry(current, entry_id)
    if entry.status != Status.WAITING:
        raise ValidationError(NOT_WAITING)
    now = timezone.now()
    if reported_on > laboratory_date(now):
        raise ValidationError({"reported_on": FUTURE})
    if reported_on < laboratory_date(entry.version.signed_at):
        raise ValidationError({"reported_on": BEFORE_SIGNING})
    return _settle(
        current,
        entry,
        "reportable_case.reported",
        status=Status.REPORTED,
        reported_on=reported_on,
        method=method,
        decided_at=now,
        decided_by=current,
    )


@transaction.atomic
def record_not_reportable(*, actor, entry_id, reason):
    """The case does not have to be reported to this registry, and why."""
    current = _held(actor, require_worker)
    reason = _reason(reason)
    entry = _entry(current, entry_id)
    if entry.status != Status.WAITING:
        raise ValidationError(NOT_WAITING)
    entry.reason = reason
    return _settle(
        current,
        entry,
        "reportable_case.not_reportable",
        reason=reason,
        status=Status.NOT_REPORTABLE,
        decided_at=timezone.now(),
        decided_by=current,
    )


@transaction.atomic
def return_to_queue(*, actor, entry_id, reason):
    """Take back an outcome. The case waits again, still counted from its signing. The audit
    history keeps the outcome and this reason."""
    current = _held(actor, require_worker)
    reason = _reason(reason)
    entry = _entry(current, entry_id)
    # A new statement after the lock: a later report queued meanwhile is seen.
    if refused := refusal(entry):
        raise ValidationError(refused)
    entry.reason = ""
    return _settle(
        current,
        entry,
        "reportable_case.returned",
        reason=reason,
        status=Status.WAITING,
        reported_on=None,
        method="",
        decided_at=None,
        decided_by=None,
    )
