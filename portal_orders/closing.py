"""Closing a portal order that will not be accessioned, and reopening it.

Staff who accession cases close an order without a case when the practice withdrew it or sent
another in its place, and reopen it, for example when the specimens arrive after all. Neither needs
Can view patient information, and nothing here reads the patient. The order never changes: each
closing (OrderClosing) and reopening (OrderReopening) is a record beside it, kept with its person,
time and reason. The practice sees that its order is withdrawn or replaced and when, never the
reason or who closed it.

Locks: the acting account, then the order and the order that replaces it FOR UPDATE, in id order.
portal_orders.accession.hold takes the same lock, so closing, reopening and accessioning one order
are decided one after the other, and of two orders closed at once in favor of each other the second
is refused. The form sends the latest closing it showed (`seen`), so what someone else closed or
reopened meanwhile refuses the save. The database keeps the same rules (migration 0006).
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import OuterRef, Subquery

from accounts.acting import hold_actor
from cases.models import case_label
from catalog.services import _text
from core.audit import record_event
from core.concurrency import at_read_committed
from core.signoffs import name_of

from .accession import live, refuse_closed, with_case
from .models import (
    MARKED,
    REASON_MAX,
    ClosingOutcome,
    OrderClosing,
    OrderReopening,
    PortalOrder,
)
from .permissions import require_reader

NO_ORDER = "Choose a portal order from the list."
HAS_CASE = (
    "{order} was accessioned as case {case}. An order with a case that is not cancelled cannot be "
    "closed. Nothing was saved."
)
IS_REOPENED = "{person} reopened {order}. Nothing was saved."
MEANWHILE = (
    "{order} was closed and reopened after you opened this page. Nothing was saved. Open the order "
    "again before you close it."
)
NEEDS_NUMBER = "Enter the request number of the order that replaces this one."
NOT_FOUND = "{client} has no order with this request number."
ITSELF = "Enter the number of another order. This is the order you are closing."
REPLACEMENT_CLOSED = "{order} is closed. Enter an order that is not closed."
NOT_REPLACED = "Clear this number, or choose Replaced by another order."


def with_state(orders):
    """`orders` with the case accessioned from each (accession.with_case) and the closing in force:
    closing_pk, closed_outcome, closed_at and replacement_pk, None while there is none."""
    found = OrderClosing.in_force().filter(order_id=OuterRef("pk"))
    return with_case(orders).annotate(
        closing_pk=Subquery(found.values("pk")[:1]),
        closed_outcome=Subquery(found.values("outcome")[:1]),
        closed_at=Subquery(found.values("closed_at")[:1]),
        replacement_pk=Subquery(found.values("replacement_id")[:1]),
    )


def closings_of(order):
    """Every closing of `order` with its reopening, oldest first."""
    return list(
        OrderClosing.objects.filter(order_id=order.pk)
        .select_related("closed_by", "reopening__reopened_by", "replacement")
        .defer(*(f"replacement__{name}" for name in MARKED))
        .order_by("pk")
    )


def _numbered(order, number):
    """The order of the same organization with this request number, read without the patient."""
    return (
        PortalOrder.objects.defer(*MARKED)
        .filter(
            number=_text("replacement", number or "").strip().upper(), client_id=order.client_id
        )
        .first()
    )


def find_replacement(order, number):
    """The order `number` names as the one that replaces `order`, read without the patient. Refused
    on the form's field unless it is another order of the same organization, not closed itself."""
    if not (number or "").strip():
        raise ValidationError({"replacement": NEEDS_NUMBER})
    found = _numbered(order, number)
    if found is None:
        raise ValidationError({"replacement": NOT_FOUND.format(client=order.client_name)})
    if found.pk == order.pk:
        raise ValidationError({"replacement": ITSELF})
    if OrderClosing.in_force().filter(order=found).exists():
        raise ValidationError({"replacement": REPLACEMENT_CLOSED.format(order=found.number)})
    return found


def _reason(value):
    value = _text("reason", value or "").strip()
    if not value:
        raise ValidationError({"reason": "A reason is required."})
    if len(value) > REASON_MAX:
        raise ValidationError({"reason": f"Keep the reason to {REASON_MAX:,} characters."})
    return value


def _held(actor):
    require_reader(actor)
    if not at_read_committed():
        raise RuntimeError("An order is closed and reopened at READ COMMITTED.")
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require_reader(current)
    return current


def _locked(pks):
    """The orders, locked in id order and read without the patient, by id."""
    rows = PortalOrder.objects.select_for_update().defer(*MARKED).filter(pk__in=pks).order_by("pk")
    return {row.pk: row for row in rows}


@transaction.atomic
def close_order(*, actor, order_id, seen, outcome, reason, replacement=""):
    """Close order `order_id`, which has no case or only cancelled ones. `outcome` is a
    ClosingOutcome, `replacement` the request number of the order sent in its place, and `seen` the
    id of the latest closing the form showed, or None. Audited as `portal_order.closed`."""
    current = _held(actor)
    reason = _reason(reason)
    if outcome not in ClosingOutcome.values:
        raise ValidationError({"outcome": "Choose why the order is closed."})
    order = PortalOrder.objects.defer(*MARKED).filter(pk=order_id).first()
    if order is None:
        raise ValidationError(NO_ORDER)
    replaced = outcome == ClosingOutcome.REPLACED
    other = _numbered(order, replacement) if replaced else None
    order = _locked({order.pk, other.pk if other else order.pk})[order.pk]
    # Fresh statements after the locks see what others just committed. What someone else did to this
    # order is said before anything about its replacement.
    latest = refuse_closed(order)
    case = live().filter(order=order).values_list("case__number", "case__is_demonstration").first()
    if case is not None:
        raise ValidationError(
            HAS_CASE.format(order=order.number, case=case_label(*case)), code="accessioned"
        )
    if (latest.pk if latest else None) != seen:
        raise ValidationError(MEANWHILE.format(order=order.number), code="stale")
    if not replaced and (replacement or "").strip():
        raise ValidationError({"replacement": NOT_REPLACED})
    named = find_replacement(order, replacement) if replaced else None
    closing = OrderClosing.objects.create(
        order=order, outcome=outcome, replacement=named, reason=reason, closed_by=current
    )
    record_event(
        actor=current,
        action="portal_order.closed",
        obj=order,
        after={
            "number": order.number,
            "closing": closing.pk,
            "outcome": outcome,
            "replacement": named.number if named else None,
        },
        reason=reason,
    )
    return closing


@transaction.atomic
def reopen_order(*, actor, order_id, seen, reason):
    """Reopen order `order_id`, closed by closing `seen`, so that it can be accessioned. Audited as
    `portal_order.reopened`."""
    current = _held(actor)
    reason = _reason(reason)
    order = _locked([order_id]).get(order_id)
    if order is None:
        raise ValidationError(NO_ORDER)
    shown = (
        OrderClosing.objects.filter(pk=seen, order=order)
        .select_related("reopening__reopened_by")
        .first()
    )
    if shown is None:
        raise ValidationError(NO_ORDER)
    if hasattr(shown, "reopening"):
        raise ValidationError(
            IS_REOPENED.format(person=name_of(shown.reopening.reopened_by), order=order.number),
            code="reopened",
        )
    reopening = OrderReopening.objects.create(closing=shown, reason=reason, reopened_by=current)
    record_event(
        actor=current,
        action="portal_order.reopened",
        obj=order,
        before={"closing": shown.pk, "outcome": shown.outcome},
        after={"number": order.number},
        reason=reason,
    )
    return reopening
