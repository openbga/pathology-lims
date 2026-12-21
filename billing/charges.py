"""A case's charge lines: made from the laboratory's rules, added, reviewed, voided and exported.

What a rule finds (`items`). For each active rule, the case's items its event names, each with the
laboratory date of the service:

- Part grossed: each part with its grossing record, on the day it was grossed.
- Block: each block the laboratory made (not a received block, not a withdrawn one), on the day it
  was made.
- Slide: each slide the laboratory cut or prepared (not a received slide, not a rejected one), on
  the day it was cut.
- Stain: each slide of the rule's stain that was stained and not rejected, on the day it was
  stained (a received slide stained here too).
- Procedure: each part obtained by the rule's procedure and not rejected at receipt, on the day
  the case was received.
- Case signed out: the case, on the day its original report was signed.

Outside the sealed demonstration (core.demo), a demonstration case takes no new line and an export
leaves out any it has, so nothing synthetic reaches a laboratory's billing system.

Who: billing staff (billing.permissions), checked again on the account as the change holds it.
Exporting also needs Can view patient information: the file holds patient and coverage details.

How. Making the lines (`make_lines`) locks the case, refuses a cancelled one, and adds a line for
each rule and item that has none, voided or not: a voided line is never made again, and a second
press adds only what is missing. Each line copies the rule's code, description, units and
component as they are then. Adding a line (`add_line`) needs a reason. Reviewing (`review_lines`)
takes the lines the page showed to review, and refuses if any is no longer to review; like
voiding, it works on a cancelled case too, so lines made before a cancellation are settled. Voiding
(`void_line`) needs a reason and refuses an exported line: correct an exported charge in the
billing system. An export (`export_lines`) takes every ready line (reviewed, not voided, not
exported) with a service date in the period, once; outside the sealed demonstration, never a line
of a demonstration case. Each change records an attributed audit event
in its transaction; none holds patient information (the lines name case numbers and item
identifiers only).

Lock order: the case, then its lines by id; an export locks lines only, by id.
"""

import datetime
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.acting import hold_actor
from cases.days import laboratory_date
from cases.models import Case
from catalog.services import _reason, _whole
from core.audit import record_event, snapshot

from .models import (
    REASON_MAX,
    STATE_CONDITIONS,
    ChargeEvent,
    ChargeExport,
    ChargeLine,
    ChargeRule,
    LineState,
    SourceKind,
)
from .permissions import require_biller, require_exporter
from .rules import charge_values

CASE_MISSING = "Choose a case from the list."
CANCELLED = "This case is cancelled: it takes no new charge lines."
DEMONSTRATION = (
    "This is a demonstration case: outside the demonstration it takes no charge lines, so none "
    "reaches the billing system."
)
LINES_CHANGED = "These charge lines changed. Review them as they are now."
EXPORTED = "This line was exported. Correct an exported charge in the billing system."
VOIDED = "This line is already voided."
NOTHING_TO_REVIEW = "Choose at least one line to review."
NOTHING_READY = "No ready lines have a service date in this period."
PERIOD_ORDER = "The period cannot end before it starts."


@dataclass(frozen=True)
class Item:
    """One item a rule charges for: its kind and id, its identifier and the service date."""

    kind: str
    pk: int
    label: str
    service_date: datetime.date


def _held(actor, check):
    check(actor)  # who asks, before anything is locked
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    check(current)
    return current


def _locked_case(case_id, *, open_only=True):
    if not _whole(case_id) or not 0 < case_id < 2**63:
        raise ValidationError(CASE_MISSING)
    case = (
        Case.objects.select_for_update()
        .filter(pk=case_id)
        .only("pk", "number", "cancelled_at", "received_at", "is_demonstration")
        .first()
    )
    if case is None:
        raise ValidationError(CASE_MISSING)
    if open_only and case.cancelled_at is not None:
        raise ValidationError(CANCELLED)
    if open_only and case.is_demonstration and not sealed_demonstration():
        raise ValidationError(DEMONSTRATION)
    return case


def _reason_text(reason, name="reason"):
    try:
        value = _reason(reason)
    except ValidationError:
        raise ValidationError({name: "A reason is required."}) from None
    if len(value) > REASON_MAX:
        raise ValidationError({name: f"Keep the reason to {REASON_MAX} characters."})
    return value


def items(case, rule):
    """The case's items `rule` charges for, in their order on the case."""
    from histology.models import Block, Grossing, Slide, SlideKind, block_label, slide_label
    from reports.models import ReportVersion, VersionKind

    number = case.number
    if rule.event == ChargeEvent.PART_GROSSED:
        rows = Grossing.objects.filter(part__case=case).order_by("part__sequence")
        return [
            Item(SourceKind.PART, pk, f"{number}-{designator}", laboratory_date(at))
            for pk, designator, at in rows.values_list("part_id", "part__designator", "grossed_at")
        ]
    if rule.event == ChargeEvent.PROCEDURE:
        rows = case.parts.filter(procedure_id=rule.procedure_id, rejection__isnull=True).order_by(
            "sequence"
        )
        received = laboratory_date(case.received_at)
        return [
            Item(SourceKind.PART, pk, f"{number}-{designator}", received)
            for pk, designator in rows.values_list("pk", "designator")
        ]
    if rule.event == ChargeEvent.BLOCK:
        rows = Block.objects.filter(
            part__case=case, received=False, withdrawn_at__isnull=True
        ).order_by("part__sequence", "number")
        return [
            Item(SourceKind.BLOCK, pk, block_label(number, designator, n), laboratory_date(at))
            for pk, designator, n, at in rows.values_list(
                "pk", "part__designator", "number", "created_at"
            )
        ]
    if rule.event in (ChargeEvent.SLIDE, ChargeEvent.STAIN):
        rows = Slide.objects.filter(part__case=case, rejected_at__isnull=True)
        if rule.event == ChargeEvent.SLIDE:
            rows = rows.exclude(kind=SlideKind.RECEIVED).filter(cut_at__isnull=False)
            when = "cut_at"
        else:
            rows = rows.filter(stain_revision__stain_id=rule.stain_id, stained_at__isnull=False)
            when = "stained_at"
        rows = rows.order_by("part__sequence", "block__number", "number")
        return [
            Item(
                SourceKind.SLIDE,
                pk,
                slide_label(number, designator, block_number, n),
                laboratory_date(at),
            )
            for pk, designator, block_number, n, at in rows.values_list(
                "pk", "part__designator", "block__number", "number", when
            )
        ]
    if rule.event == ChargeEvent.SIGNED_OUT:
        signed = (
            ReportVersion.objects.filter(report__case=case, kind=VersionKind.ORIGINAL)
            .values_list("signed_at", flat=True)
            .first()
        )
        return (
            []
            if signed is None
            else [Item(SourceKind.CASE, case.pk, number, laboratory_date(signed))]
        )
    raise ValueError(f"Unknown charge event {rule.event!r}.")


def _created(actor, line):
    record_event(actor=actor, action="chargeline.created", obj=line, after=snapshot(line))


@transaction.atomic
def make_lines(*, actor, case_id):
    """Add the case's missing lines from the active rules: one for each rule and item that has
    none. Returns the lines made (none when every line exists)."""
    actor = _held(actor, require_biller)
    case = _locked_case(case_id)
    made = set(
        ChargeLine.objects.filter(case=case, rule__isnull=False).values_list(
            "rule_id", "source_kind", "source_id"
        )
    )
    now = timezone.now()
    lines = []
    for rule in ChargeRule.objects.filter(is_active=True).order_by("event", "code", "pk"):
        for item in items(case, rule):
            if (rule.pk, item.kind, item.pk) in made:
                continue
            line = ChargeLine(
                case=case,
                rule=rule,
                source_kind=item.kind,
                source_id=item.pk,
                item=item.label,
                code=rule.code,
                description=rule.description,
                units=rule.units,
                component=rule.component,
                service_date=item.service_date,
                created_at=now,
                created_by=actor,
            )
            line.save()
            _created(actor, line)
            lines.append(line)
    return lines


@transaction.atomic
def add_line(*, actor, case_id, code, description, units, component, service_date, reason):
    """Add a line no rule made, with the reason for it."""
    actor = _held(actor, require_biller)
    values = charge_values(code, description, units, component)
    if not isinstance(service_date, datetime.date) or isinstance(service_date, datetime.datetime):
        raise ValidationError({"service_date": "Give the service date."})
    reason = _reason_text(reason)
    case = _locked_case(case_id)
    line = ChargeLine(
        case=case,
        **values,
        service_date=service_date,
        created_by=actor,
        added_reason=reason,
    )
    line.full_clean(exclude=["case", "created_by"])
    line.save()
    record_event(
        actor=actor, action="chargeline.added", obj=line, after=snapshot(line), reason=reason
    )
    return line


def _ids(values):
    if not isinstance(values, (list, tuple, set, frozenset)) or not values:
        raise ValidationError(NOTHING_TO_REVIEW)
    if not all(_whole(value) and 0 < value < 2**63 for value in values):
        raise ValidationError(LINES_CHANGED)
    return sorted(set(values))


@transaction.atomic
def review_lines(*, actor, case_id, line_ids):
    """Mark the case's lines `line_ids` (those the page showed to review) as reviewed: each is
    then ready for an export. Refused whole if any is no longer to review."""
    actor = _held(actor, require_biller)
    ids = _ids(line_ids)
    case = _locked_case(case_id, open_only=False)
    lines = list(
        ChargeLine.objects.select_for_update()
        .filter(case=case, pk__in=ids)
        .filter(STATE_CONDITIONS[LineState.TO_REVIEW])
        .order_by("pk")
    )
    if len(lines) != len(ids):
        raise ValidationError(LINES_CHANGED)
    now = timezone.now()
    for line in lines:
        before = snapshot(line)
        line.reviewed_at, line.reviewed_by = now, actor
        line.save(update_fields=["reviewed_at", "reviewed_by"])
        record_event(
            actor=actor, action="chargeline.reviewed", obj=line, before=before, after=snapshot(line)
        )
    return lines


@transaction.atomic
def void_line(*, actor, case_id, line_id, reason):
    """Void a line with the reason: it is then never exported, and making the lines again does
    not make it again."""
    actor = _held(actor, require_biller)
    reason = _reason_text(reason)
    if not _whole(line_id) or not 0 < line_id < 2**63:
        raise ValidationError(LINES_CHANGED)
    case = _locked_case(case_id, open_only=False)
    line = ChargeLine.objects.select_for_update().filter(case=case, pk=line_id).first()
    if line is None:
        raise ValidationError(LINES_CHANGED)
    if line.voided_at is not None:
        raise ValidationError(VOIDED)
    if line.export_id is not None:
        raise ValidationError(EXPORTED)
    before = snapshot(line)
    line.voided_at, line.voided_by, line.void_reason = timezone.now(), actor, reason
    line.save(update_fields=["voided_at", "voided_by", "void_reason"])
    record_event(
        actor=actor,
        action="chargeline.voided",
        obj=line,
        before=before,
        after=snapshot(line),
        reason=reason,
    )
    return line


def sealed_demonstration():
    from core import demo
    from core.models import Lab

    lab = Lab.objects.filter(pk=1).first()
    return lab is not None and demo.is_sealed(lab)


def _date(name, value):
    if not isinstance(value, datetime.date) or isinstance(value, datetime.datetime):
        raise ValidationError({name: "Give a date."})
    return value


@transaction.atomic
def export_lines(*, actor, period_from, period_to):
    """Take every ready line with a service date from `period_from` to `period_to` into a new
    export. Its file (billing.selectors.export_rows) is downloaded from the Exports page."""
    actor = _held(actor, require_exporter)
    start, end = _date("period_from", period_from), _date("period_to", period_to)
    if end < start:
        raise ValidationError({"period_to": PERIOD_ORDER})
    ready = ChargeLine.objects.select_for_update(of=("self",)).filter(
        STATE_CONDITIONS[LineState.READY], service_date__range=(start, end)
    )
    if not sealed_demonstration():
        # Demonstration cases left in a laboratory's own installation never reach its billing
        # system (as core.quality leaves them out of its indicators). They take no new line
        # (_locked_case); this keeps out any made while the installation was sealed.
        ready = ready.filter(case__is_demonstration=False)
    lines = list(ready.order_by("pk").only("pk"))
    if not lines:
        raise ValidationError(NOTHING_READY)
    export = ChargeExport.objects.create(
        period_from=start, period_to=end, exported_by=actor, line_count=len(lines)
    )
    ids = [line.pk for line in lines]
    ChargeLine.objects.filter(pk__in=ids).update(export=export)
    record_event(
        actor=actor,
        action="chargeexport.created",
        obj=export,
        after={**snapshot(export), "lines": ids},
    )
    return export
