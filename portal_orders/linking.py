"""Linking a portal order to a case accessioned without it, and removing a link that was wrong.

Staff who accession cases and may see patient information link an order that has no case to one that
already exists, open or signed out, after comparing the two. The link is an OrderAccession with a
reason: the order then counts as accessioned, and its requisition as on file for the case
(portal_orders.accession). Nothing is copied to the case or changed on it. A link made this way can
be removed with a reason (OrderUnlinking) while its case is not cancelled. The practice sees the
case number and nothing else of this.

What was compared: the page sends back the evidence of the case as it showed it (`evidence`), and
the save works it out again under the locks. A case moved, corrected, signed out or cancelled since,
a corrected patient, or an order or case linked meanwhile refuses the save.

Locks, in the order of cases.services: the acting account, the order FOR UPDATE, then (linking) the
case's patient FOR SHARE, then the case FOR UPDATE. The database keeps the same rules (migration
0008).
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils.crypto import salted_hmac

from cases.models import Case, Part, case_label
from cases.selectors import case_facts, case_records
from cases.status import is_closed
from catalog.models import CaseKind
from catalog.services import _text
from core.audit import record_event
from core.patient_information import may_view
from core.signoffs import name_of
from jobs.locks import share_lock
from patients.models import Patient

from .accession import order_of, refuse_closed, refuse_taken
from .closing import NO_ORDER, _held, _locked, _reason
from .models import OrderAccession, OrderClosing, OrderUnlinking

NEEDS_VIEW = "Linking a portal order to a case needs Can view patient information."
NEEDS_NUMBER = "Enter the case number."
NOT_FOUND = "There is no case with this number that you can open."
IS_CANCELLED = "Case {case} is cancelled. Enter a case that is not cancelled."
OTHER_CLIENT = "Case {case} is not a case of {client}."
NOT_SURGICAL = "Case {case} is not a surgical pathology case."
HAS_ORDER = "Case {case} already has order {order}."
CHECK_CASE = "Compare the order with the case shown above, then confirm and save."
CHANGED = (
    "The case or the order changed after you opened this page. Nothing was saved. The page shows "
    "them as they are now: compare them again."
)
IS_REMOVED = "{person} already removed this link. Nothing was saved."
FROM_ORDER = "Case {case} was accessioned from this order, so the link stays. Nothing was saved."
CASE_CANCELLED = "Case {case} is cancelled and keeps its order. Nothing was saved."


def links_of(order):
    """Every link of `order` made afterwards, with its removal, oldest first."""
    return list(
        OrderAccession.objects.filter(order_id=order.pk)
        .exclude(reason="")
        .select_related("case", "accessioned_by", "removal__removed_by")
        .only(
            "order_id",
            "reason",
            "accessioned_at",
            "accessioned_by",
            "removal",
            "case__number",
            "case__is_demonstration",
            "case__cancelled_at",
        )
        .order_by("pk")
    )


def removable(links):
    """The link of `links` (links_of) that can be removed now, or None: at most one is neither
    removed nor of a cancelled case."""
    for link in links:
        if not hasattr(link, "removal") and link.case.cancelled_at is None:
            return link
    return None


def find_case(user, order, number):
    """The case `number` names (cases.selectors.CaseFacts), to link to `order`. Refused on the
    form's field unless `user` may open it and it is a surgical pathology case of the order's
    organization, not cancelled and without an order."""
    number = _text("case_number", number or "").strip().upper()
    if not number:
        raise ValidationError({"case_number": NEEDS_NUMBER})
    pk = case_records(user).filter(number=number).first()
    facts = case_facts(user, pk, records=True, clinical=True) if pk is not None else None
    if facts is None:
        raise ValidationError({"case_number": NOT_FOUND})
    label = case_label(facts.number, facts.is_demonstration)
    if facts.cancelled_at is not None:
        refusal = IS_CANCELLED.format(case=label)
    elif facts.client_pk != order.client_id:
        refusal = OTHER_CLIENT.format(case=label, client=order.client_name)
    elif facts.case_kind != CaseKind.SURGICAL:
        refusal = NOT_SURGICAL.format(case=label)
    elif (own := order_of(facts.pk)) is not None:
        refusal = HAS_ORDER.format(case=label, order=own["number"])
    else:
        return facts
    raise ValidationError({"case_number": refusal})


def evidence(user, order, facts):
    """What the comparison of `order` with the case `facts` (find_case) shows `user`, as an opaque
    value: the case's id and a keyed digest of the revisions of the case, its parts and its patient,
    of whether the case is closed (a difference on a signed-out case belongs in the reason), and of
    the latest closing and link of the order and the latest link of the case."""
    links = OrderAccession.objects.order_by()
    shown = (
        user.pk,
        order.pk,
        OrderClosing.objects.filter(order_id=order.pk).aggregate(latest=Max("pk"))["latest"],
        links.filter(order_id=order.pk).aggregate(latest=Max("pk"))["latest"],
        links.filter(case_id=facts.pk).aggregate(latest=Max("pk"))["latest"],
        facts.revision,
        is_closed(facts.status),
        facts.patient_pk,
        Patient.objects.values_list("revision", flat=True).get(pk=facts.patient_pk),
        *Part.objects.filter(case_id=facts.pk).order_by("pk").values_list("pk", "revision"),
    )
    digest = salted_hmac("portal_orders.linking", repr(shown), algorithm="sha256").hexdigest()
    return f"{facts.pk}:{digest}"


def check_shown(shown, now):
    """Refuse a comparison made on other evidence than `now` (evidence): of another case, or of one
    that changed since."""
    if shown == now:
        return
    if (shown or "").partition(":")[0] != now.partition(":")[0]:
        raise ValidationError({"case_number": CHECK_CASE})
    raise ValidationError(CHANGED, code="changed")


def _permitted(actor):
    current = _held(actor)
    if not may_view(current):
        raise PermissionDenied(NEEDS_VIEW)
    return current


def _held_case(user, pk):
    """The case's row, held until the change commits."""
    return (
        Case.objects.select_for_update(of=("self",))
        .filter(pk__in=case_records(user).filter(pk=pk))
        .only("number", "is_demonstration", "cancelled_at")
        .first()
    )


@transaction.atomic
def link_case(*, actor, order_id, case_number, shown, reason):
    """Link order `order_id`, which has no case and is not closed, to the case `case_number` names
    (find_case), which the person compared with it. `shown`: the evidence the page was drawn with.
    Audited as `portal_order.linked`."""
    current = _permitted(actor)
    reason = _reason(reason)
    order = _locked([order_id]).get(order_id)
    if order is None:
        raise ValidationError(NO_ORDER)
    # Fresh statements after each lock see what others just committed.
    refuse_closed(order)
    refuse_taken(order)
    found = find_case(current, order, case_number)
    share_lock(Patient, [found.patient_pk])
    _held_case(current, found.pk)
    facts = find_case(current, order, case_number)
    check_shown(shown, evidence(current, order, facts))
    link = OrderAccession.objects.create(
        order=order, case_id=facts.pk, accessioned_by=current, reason=reason
    )
    record_event(
        actor=current,
        action="portal_order.linked",
        obj=order,
        after={
            "number": order.number,
            "link": link.pk,
            "case": facts.pk,
            "case_number": facts.number,
        },
        reason=reason,
    )
    return link


@transaction.atomic
def unlink_case(*, actor, order_id, seen, reason):
    """Remove link `seen` of order `order_id`, made afterwards to a case that is not cancelled.
    Audited as `portal_order.unlinked`."""
    current = _permitted(actor)
    reason = _reason(reason)
    order = _locked([order_id]).get(order_id)
    link = (
        OrderAccession.objects.filter(pk=seen, order=order)
        .select_related("removal__removed_by")
        .first()
        if order is not None
        else None
    )
    case = _held_case(current, link.case_id) if link is not None else None
    if case is None:
        raise ValidationError(NO_ORDER)
    label = case_label(case.number, case.is_demonstration)
    if hasattr(link, "removal"):
        raise ValidationError(
            IS_REMOVED.format(person=name_of(link.removal.removed_by)), code="removed"
        )
    if not link.made_afterwards:
        raise ValidationError(FROM_ORDER.format(case=label))
    if case.cancelled_at is not None:
        raise ValidationError(CASE_CANCELLED.format(case=label), code="cancelled")
    removal = OrderUnlinking.objects.create(link=link, reason=reason, removed_by=current)
    record_event(
        actor=current,
        action="portal_order.unlinked",
        obj=order,
        before={"link": link.pk, "case": case.pk, "case_number": case.number},
        after={"number": order.number},
        reason=reason,
    )
    return removal
