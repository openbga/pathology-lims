"""Changes to the laboratory's charge rules (billing.models.ChargeRule).

Who: the reference lists' keepers (billing.permissions), checked again on the account as the change
holds it (catalog.services._held_keeper). How: as retention.services changes a retention rule. The
change holds the acting account, locks the rule, rechecks the revision the form was drawn with,
refuses a save that changes nothing and records an attributed audit event with its reason in the
same transaction. A rule keeps what it charges for (its event, and its stain or procedure) and is
retired, never deleted: retire it and add another to charge for something else.
"""

from django.core.exceptions import ValidationError
from django.db import transaction

from catalog.models import Procedure, Stain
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
    CODE_MAX,
    COMPONENT_MAX,
    DESCRIPTION_MAX,
    UNITS_MAX,
    ChargeEvent,
    ChargeRule,
)

RULE_CHANGED = "This rule changed. Reload and review the current record."
EDITABLE = ("code", "description", "units", "component", "is_active")
TARGETS = {ChargeEvent.STAIN: ("stain", Stain), ChargeEvent.PROCEDURE: ("procedure", Procedure)}


def _limited(name, value, limit, *, required=True, label=None):
    value = _text(name, value).strip()
    if required and not value:
        raise ValidationError({name: f"Give the {label or name}."})
    if len(value) > limit:
        raise ValidationError({name: f"Keep this to {limit} characters."})
    return value


def charge_values(code, description, units, component):
    """What a rule or an added line charges, cleaned at the service boundary."""
    if not _whole(units) or not 1 <= units <= UNITS_MAX:
        raise ValidationError({"units": f"Give a whole number of units from 1 to {UNITS_MAX}."})
    return {
        "code": _limited("code", code, CODE_MAX),
        "description": _limited("description", description, DESCRIPTION_MAX),
        "units": units,
        "component": _limited("component", component or "", COMPONENT_MAX, required=False),
    }


def _target(event, stain, procedure):
    """The stain or procedure the event needs, as active catalog entries, and neither otherwise."""
    given = {"stain": stain, "procedure": procedure}
    needed = TARGETS.get(event)
    for name, value in given.items():
        if value is not None and (needed is None or needed[0] != name):
            raise ValidationError({name: f"Leave the {name} out of a rule for this event."})
    if needed is None:
        return {}
    name, model = needed
    value = given[name]
    pk = value.pk if isinstance(value, model) else value
    found = model.objects.filter(pk=pk, is_active=True).first() if _whole(pk) else None
    if found is None:
        raise ValidationError({name: f"Choose an active {name} from the list."})
    return {name: found}


@transaction.atomic
def create_rule(
    *, actor, event, code, description, units=1, component="", stain=None, procedure=None, reason=""
):
    actor = _held_keeper(actor)
    reason = _optional_reason(reason)
    if not isinstance(event, str) or event not in ChargeEvent.values:
        raise ValidationError({"event": "Choose what the rule charges for from the list."})
    rule = ChargeRule(
        event=event,
        **_target(event, stain, procedure),
        **charge_values(code, description, units, component),
    )
    rule.full_clean()
    rule.save()
    record_event(
        actor=actor, action="chargerule.created", obj=rule, after=snapshot(rule), reason=reason
    )
    return rule


@transaction.atomic
def update_rule(*, actor, rule_id, expected_revision, reason, **data):
    """Change a rule's code, description, units or component, or whether it is active. What it
    charges for never changes. Lines made before keep what the rule said then."""
    actor = _held_keeper(actor)
    unknown = set(data) - set(EDITABLE)
    if unknown:
        raise TypeError(f"Unexpected fields: {', '.join(sorted(unknown))}")
    pk = rule_id.pk if isinstance(rule_id, ChargeRule) else rule_id
    if not _whole(pk) or pk <= 0:
        raise ValidationError("Choose a rule from the list.")
    expected_revision = _expected_revision(expected_revision)
    reason = _reason(reason)
    rule = ChargeRule.objects.select_for_update().filter(pk=pk).first()
    if rule is None or rule.revision != expected_revision:
        raise ValidationError(RULE_CHANGED)
    before = snapshot(rule)
    values = charge_values(
        data.get("code", rule.code),
        data.get("description", rule.description),
        data.get("units", rule.units),
        data.get("component", rule.component),
    )
    for name, value in values.items():
        setattr(rule, name, value)
    if "is_active" in data:
        rule.is_active = _flag(data["is_active"], "is_active")
    rule.full_clean()
    if snapshot(rule) == before:
        raise ValidationError(NO_CHANGE)
    rule.revision += 1
    rule.save()
    record_event(
        actor=actor,
        action="chargerule.updated",
        obj=rule,
        before=before,
        after=snapshot(rule),
        reason=reason,
    )
    return rule
