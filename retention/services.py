"""Changes to the retention rules and to a case's retention hold.

Who: the reference lists' keepers (retention.permissions), checked again on the account as the
change holds it (catalog.services._held_keeper). How: as catalog.turnaround changes a target. The
change holds the acting account, locks the row it writes (the rule, or the case for a hold),
rechecks the revision the form was drawn with or the hold the page showed, refuses a save that
changes nothing and records an attributed audit event with its reason in the same transaction.
A rule keeps its item type and is retired, never deleted; a hold is released with its own reason,
never removed (migration 0002).
"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from cases.models import Case
from catalog.services import (
    NO_CHANGE,
    _expected_revision,
    _flag,
    _held_keeper,
    _optional_reason,
    _reason,
    _text,
    _whole,
)
from core.audit import record_event, snapshot

from .models import (
    PERIOD_MAX,
    REASON_MAX,
    SOURCE_MAX,
    ItemType,
    PeriodUnit,
    RetentionHold,
    RetentionRule,
    StartEvent,
)

RULE_CHANGED = "This rule changed. Reload and review the current record."
HOLD_CHANGED = "The case's retention hold changed. Reload the case and review it."
CASE_MISSING = "Choose a case from the list."
EDITABLE = ("amount", "unit", "starts_from", "source", "is_active")


def _choice(name, value, choices, message):
    if not isinstance(value, str) or value not in choices.values:
        raise ValidationError({name: message})
    return value


def _period(amount, unit):
    unit = _choice("unit", unit, PeriodUnit, "Choose days, months or years.")
    if not _whole(amount) or not 1 <= amount <= PERIOD_MAX[unit]:
        raise ValidationError(
            {"amount": f"Give a whole number from 1 to {PERIOD_MAX[unit]:,} {unit}."}
        )
    return amount, unit


def _source(value):
    value = _text("source", value).strip()
    if not value:
        raise ValidationError({"source": "Name the source of the period."})
    if len(value) > SOURCE_MAX:
        raise ValidationError({"source": f"Keep the source to {SOURCE_MAX} characters."})
    return value


def _starts(value):
    return _choice("starts_from", value, StartEvent, "Choose collection, receipt or report signed.")


@transaction.atomic
def create_rule(*, actor, item_type, amount, unit, starts_from, source, reason=""):
    actor = _held_keeper(actor)
    reason = _optional_reason(reason)
    amount, unit = _period(amount, unit)
    rule = RetentionRule(
        item_type=_choice("item_type", item_type, ItemType, "Choose an item type from the list."),
        amount=amount,
        unit=unit,
        starts_from=_starts(starts_from),
        source=_source(source),
    )
    rule.full_clean()
    rule.save()
    record_event(
        actor=actor,
        action="retentionrule.created",
        obj=rule,
        after=snapshot(rule),
        reason=reason,
    )
    return rule


@transaction.atomic
def update_rule(*, actor, rule_id, expected_revision, reason, **data):
    """Change a rule's period, its start, its source or whether it is active. Its item type never
    changes: retire the rule and add another instead."""
    actor = _held_keeper(actor)
    unknown = set(data) - set(EDITABLE)
    if unknown:
        raise TypeError(f"Unexpected fields: {', '.join(sorted(unknown))}")
    pk = rule_id.pk if isinstance(rule_id, RetentionRule) else rule_id
    if not _whole(pk) or pk <= 0:
        raise ValidationError("Choose a rule from the list.")
    expected_revision = _expected_revision(expected_revision)
    reason = _reason(reason)
    rule = RetentionRule.objects.select_for_update().filter(pk=pk).first()
    if rule is None or rule.revision != expected_revision:
        raise ValidationError(RULE_CHANGED)
    before = snapshot(rule)
    if "amount" in data or "unit" in data:
        rule.amount, rule.unit = _period(
            data.get("amount", rule.amount), data.get("unit", rule.unit)
        )
    if "starts_from" in data:
        rule.starts_from = _starts(data["starts_from"])
    if "source" in data:
        rule.source = _source(data["source"])
    if "is_active" in data:
        rule.is_active = _flag(data["is_active"], "is_active")
    rule.full_clean()
    if snapshot(rule) == before:
        raise ValidationError(NO_CHANGE)
    rule.revision += 1
    rule.save()
    record_event(
        actor=actor,
        action="retentionrule.updated",
        obj=rule,
        before=before,
        after=snapshot(rule),
        reason=reason,
    )
    return rule


def _hold_reason(value, name="reason"):
    value = _text(name, value).strip()
    if not value:
        raise ValidationError({name: "A reason is required."})
    if len(value) > REASON_MAX:
        raise ValidationError({name: f"Keep the reason to {REASON_MAX} characters."})
    return value


def _locked_case(case_id):
    if not _whole(case_id) or not 0 < case_id < 2**63:
        raise ValidationError(CASE_MISSING)
    case = Case.objects.select_for_update().filter(pk=case_id).only("pk").first()
    if case is None:
        raise ValidationError(CASE_MISSING)
    return case


def _hold_facts(hold):
    """What the audit event records of a hold: no patient information, the reasons as written
    (AGENTS.md rule 4)."""
    return {
        "case": hold.case_id,
        "reason": hold.reason,
        "released_at": hold.released_at.isoformat() if hold.released_at else None,
        "release_reason": hold.release_reason,
    }


@transaction.atomic
def place_hold(*, actor, case_id, reason):
    """Keep every item of the case whatever its retain-until date, until the hold is released.
    A cancelled or signed-out case can be held too: retention outlasts the work."""
    actor = _held_keeper(actor)
    reason = _hold_reason(reason)
    case = _locked_case(case_id)
    if RetentionHold.objects.filter(case=case, released_at__isnull=True).exists():
        raise ValidationError(HOLD_CHANGED)
    hold = RetentionHold.objects.create(case=case, reason=reason, placed_by=actor)
    record_event(
        actor=actor,
        action="retentionhold.placed",
        obj=hold,
        after=_hold_facts(hold),
        reason=reason,
    )
    return hold


@transaction.atomic
def release_hold(*, actor, case_id, hold_id, reason):
    """End the case's open hold `hold_id`, the one the page showed. Its items are then kept until
    their retain-until dates again."""
    actor = _held_keeper(actor)
    reason = _hold_reason(reason)
    case = _locked_case(case_id)
    if not _whole(hold_id):
        raise ValidationError(HOLD_CHANGED)
    hold = (
        RetentionHold.objects.select_for_update()
        .filter(pk=hold_id, case=case, released_at__isnull=True)
        .first()
    )
    if hold is None:
        raise ValidationError(HOLD_CHANGED)
    before = _hold_facts(hold)
    hold.released_by = actor
    hold.released_at = timezone.now()
    hold.release_reason = reason
    hold.save(update_fields=["released_by", "released_at", "release_reason"])
    record_event(
        actor=actor,
        action="retentionhold.released",
        obj=hold,
        before=before,
        after=_hold_facts(hold),
        reason=reason,
    )
    return hold
