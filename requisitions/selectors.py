"""Staff follow-up lists, history and the evidence a form carries back.

Lists return querysets for filtering and counting. Pages receive projections only, with
names of contact participants confined to the accessioner's history. The bench needs
just the part status. No selector here opens a portal account's cases.
"""

import json
from dataclasses import dataclass, replace

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Exists, F, Max, OuterRef, Q, Subquery, Sum, TextField
from django.db.models.functions import Cast
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from attachments.models import Attachment
from attachments.services import may_withdraw
from cases.models import Case, Part
from cases.permissions import require_accessioner
from cases.selectors import case_records, open_cases, readable_cases
from catalog.models import CaseKind
from clients.models import ClientContact
from consultations.models import ReceiptRevision
from core.concurrency import one_reading
from core.patient_information import may_view
from core.signoffs import name_of

from .models import Contact, Deficiency, DeficiencyReason, OralRequest, Outcome
from .status import holds, issue_sequence

AUTHORIZATIONS = OralRequest._meta.label_lower
STALE = "This page is out of date. Review the current record and try again."
SALT = "requisitions.shown"
MAX_AGE = 12 * 60 * 60


def offered_reasons(user):
    require_accessioner(user)
    return DeficiencyReason.objects.filter(is_active=True)


def available_contacts(user, case_id):
    """Active contacts serving the case's site, or the whole ordering organization."""
    require_accessioner(user)
    return _serving_contacts(readable_cases(user).filter(pk=case_id))


def receipt_history(user, case_id):
    """Every correction adds one immutable row, even when two changes share a timestamp."""
    require_accessioner(user)
    return ReceiptRevision.objects.filter(
        line__consultation_id__in=readable_cases(user).filter(pk=case_id),
        sequence__gt=1,
    ).aggregate(corrections=Count("pk"), latest=Max("recorded_at"))


def _serving_contacts(case):
    """The caller supplies one authorized ordering case. Archived routes still count."""
    return (
        ClientContact.objects.filter(is_active=True, client_id__in=case.values("client_id"))
        .filter(Q(sites__isnull=True) | Q(sites__in=case.values("site_id")))
        .select_related("client")
        .only("name", "revision", "client__name")
    )


def open_deficiencies(user):
    """An unresolved administrative issue can remain on the list after signing."""
    require_accessioner(user)
    return Deficiency.objects.filter(case__in=readable_cases(user), decision__isnull=True)


def held_cases(user):
    """One row per held case, with the time of its oldest outstanding hold."""
    require_accessioner(user)
    oldest = holds(OuterRef("pk")).order_by("raised_at", "pk").values("raised_at")[:1]
    return (
        Case.objects.filter(pk__in=open_cases(user))
        .annotate(oldest_hold=Subquery(oldest))
        .filter(oldest_hold__isnull=False)
    )


def _requests(scope):
    active = Attachment.objects.filter(
        owner_type=AUTHORIZATIONS,
        owner_id=Cast(OuterRef("pk"), TextField()),
        withdrawn_at__isnull=True,
    )
    return OralRequest.objects.filter(case__in=scope).annotate(authorized=Exists(active))


def oral_requests(user, pending=True):
    """Pending (or all) oral requests, including signed cases."""
    require_accessioner(user)
    rows = _requests(readable_cases(user))
    return rows.filter(authorized=False) if pending else rows


@dataclass(frozen=True)
class PartStatus:
    designator: str
    holding: bool
    rejected: bool
    grossed: bool
    blocks: int
    slides: int
    diagnosed: bool
    results: int = 0

    @property
    def has_material(self):
        return self.grossed or bool(self.blocks or self.slides or self.results)


def part_statuses(user, case_id):
    """Part id to status in letter order. Counts include the history of rejected parts."""
    from histology.models import Block, Slide
    from signout.models import DiagnosisPart

    def count(model):
        grouped = (
            model.objects.filter(part_id=OuterRef("pk"))
            .order_by()
            .values("part_id")
            .annotate(total=Count("pk"))
        )
        return Subquery(grouped.values("total"))

    pending = holds(case_id).filter(Q(part_id=OuterRef("pk")) | Q(part=None))
    diagnosed = DiagnosisPart.objects.filter(
        part_id=OuterRef("pk"), released_at__isnull=True, diagnosis__removed_at__isnull=True
    )
    parts = (
        Part.objects.filter(case__in=case_records(user).filter(pk=case_id))
        .order_by("sequence")
        .values(
            "pk",
            "designator",
            holding=Exists(pending),
            rejected=Q(rejection__isnull=False),
            grossed=Q(grossing__isnull=False),
            block_count=count(Block),
            slide_count=count(Slide),
            diagnosed=Exists(diagnosed),
        )
    )
    return {
        row["pk"]: PartStatus(
            row["designator"],
            row["holding"],
            row["rejected"],
            row["grossed"],
            row["block_count"] or 0,
            row["slide_count"] or 0,
            row["diagnosed"],
        )
        for row in parts
    }


def with_results(case_id, statuses):
    """These statuses with the number of open test orders that have a result, for the review that a
    rejection asks for: a rejected specimen's results can no longer be corrected or reviewed. Only a
    clinical case has any."""
    if not Case.objects.filter(pk=case_id, case_type__kind=CaseKind.CLINICAL).exists():
        return statuses
    from clinical.models import ClinicalOrder

    counts = dict(
        ClinicalOrder.objects.filter(
            part_id__in=statuses, cancelled_at__isnull=True, results__sequence=1
        )
        .order_by()
        .values_list("part_id")
        .annotate(total=Count("pk"))
    )
    return {pk: replace(row, results=counts.get(pk, 0)) for pk, row in statuses.items()}


@sensitive_variables()
def _contacts(**subject):
    """Grouped on scoped subject ids only. Never return a live account or directory record."""
    groups = {}
    records = (
        Contact.objects.filter(**subject)
        .select_related("recorded_by")
        .only(
            "deficiency_id",
            "oral_request_id",
            "staff_name",
            "client_name",
            "occurred_at",
            "method",
            "result",
            "receipt_corrections",
            "recorded_at",
            "recorded_by__first_name",
            "recorded_by__last_name",
            "recorded_by__username",
        )
    )
    for row in records:
        groups.setdefault(row.deficiency_id or row.oral_request_id, []).append(
            {
                "pk": row.pk,
                "staff_name": row.staff_name,
                "client_name": row.client_name,
                "occurred_at": row.occurred_at,
                "method": row.method,
                "method_label": row.get_method_display(),
                "result": row.result,
                "receipt_corrections": row.receipt_corrections,
                "result_label": row.get_result_display(),
                "recorded_by": name_of(row.recorded_by),
                "recorded_at": row.recorded_at,
            }
        )
    return groups


def _decision(row):
    if row is None:
        return None
    return {
        "pk": row.pk,
        "outcome": row.outcome,
        "outcome_label": Outcome(row.outcome).label,
        "parts": row.parts,
        "note": row.note,
        "condition": row.condition,
        "disposition": row.disposition,
        "confirmation_id": row.confirmation_id,
        "reviewed_material": row.reviewed_material,
        "decided_at": row.decided_at,
        "decided_by": name_of(row.decided_by),
    }


@sensitive_variables()
def case_deficiencies(user, case_id):
    """The accessioner's history, including contacts and decisions, oldest first."""
    require_accessioner(user)
    rows = list(
        Deficiency.objects.filter(case__in=case_records(user).filter(pk=case_id))
        .select_related("raised_by", "decision__decided_by")
        .only(
            "case_id",
            "part_id",
            "reason_name",
            "note",
            "holding",
            "specimen_failure",
            "raised_at",
            "raised_by__first_name",
            "raised_by__last_name",
            "raised_by__username",
            "decision__outcome",
            "decision__parts",
            "decision__note",
            "decision__condition",
            "decision__disposition",
            "decision__confirmation_id",
            "decision__reviewed_material",
            "decision__decided_at",
            "decision__decided_by__first_name",
            "decision__decided_by__last_name",
            "decision__decided_by__username",
        )
        .annotate(designator=F("part__designator"))
    )
    contacts = _contacts(deficiency_id__in=[row.pk for row in rows])
    return [
        {
            "pk": row.pk,
            "case_id": row.case_id,
            "part_id": row.part_id,
            "designator": row.designator,
            "reason_name": row.reason_name,
            "note": row.note,
            "holding": row.holding,
            "specimen_failure": row.specimen_failure,
            "raised_at": row.raised_at,
            "raised_by": name_of(row.raised_by),
            "decision": _decision(getattr(row, "decision", None)),
            "contacts": contacts.get(row.pk, []),
        }
        for row in rows
    ]


@sensitive_variables()
def case_oral_request(user, case_id):
    """The request, solicitation history and file references. Never return file names."""
    require_accessioner(user)
    row = (
        _requests(case_records(user))
        .filter(case_id=case_id)
        .select_related("recorded_by")
        .only(
            "case_id",
            "requested_at",
            "recorded_at",
            "reason",
            "recorded_by__first_name",
            "recorded_by__last_name",
            "recorded_by__username",
        )
        .first()
    )
    if row is None:
        return None
    files = Attachment.objects.filter(owner_type=AUTHORIZATIONS, owner_id=str(row.pk))
    return {
        "pk": row.pk,
        "case_id": row.case_id,
        "requested_at": row.requested_at,
        "recorded_at": row.recorded_at,
        "recorded_by": name_of(row.recorded_by),
        "reason": row.reason,
        "authorized": row.authorized,
        "contacts": _contacts(oral_request_id=row.pk).get(row.pk, []),
        "files": list(files.values("pk", "uploaded_at", "extension", "withdrawn_at")),
    }


def _digest(state):
    return salted_hmac(SALT, json.dumps(state), algorithm="sha256").hexdigest()


def _state(user, case_id, action, target_id, *, file_pk=None, lock=False):
    """Only a keyed digest goes to the browser. No directory values or patient details."""
    from histology.checking import handoffs, histology_work
    from signout.models import DiagnosisRevision

    case = readable_cases(user).filter(pk=case_id)
    if action == "withdraw":
        if not may_withdraw(user) or not may_view(user):
            raise PermissionDenied("You cannot withdraw this authorization.")
        row = case.filter(oral_request__pk=target_id).values("revision", "patient_id").first()
        if row is None or target_id is None:
            raise OralRequest.DoesNotExist
        active = list(
            Attachment.objects.filter(
                owner_type=AUTHORIZATIONS, owner_id=str(target_id), withdrawn_at__isnull=True
            )
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        if file_pk not in active:
            raise OralRequest.DoesNotExist
        return _digest([user.pk, case_id, action, target_id, file_pk, row, active])
    row = case.values("revision", "oral_request__pk", "case_type__kind").first()
    if row is None:
        raise Case.DoesNotExist
    clinical = row.pop("case_type__kind") == CaseKind.CLINICAL
    parts = Part.objects.filter(case_id=case_id).aggregate(total=Sum("revision"))
    state = [user.pk, case_id, action, target_id, row, parts, issue_sequence(case_id)]
    if action in ("contact", "decide"):
        holding = (
            Deficiency.objects.filter(pk=target_id, case_id=case_id)
            .values_list("holding", flat=True)
            .first()
        )
        if holding is None:
            raise Deficiency.DoesNotExist
        state.append(Contact.objects.filter(deficiency_id=target_id).count())
        if holding and (corrections := receipt_history(user, case_id)["corrections"]):
            state.append({"receipt_corrections": corrections})
    elif action in ("solicit", "authorize"):
        if target_id is None or row["oral_request__pk"] != target_id:
            raise OralRequest.DoesNotExist
        files = Attachment.objects.filter(owner_type=AUTHORIZATIONS, owner_id=str(target_id))
        state.append(files.aggregate(total=Count("pk"), withdrawn=Count("withdrawn_at")))
        state.append(Contact.objects.filter(oral_request_id=target_id).count())
    elif action not in ("raise", "oral") or target_id is not None:
        raise ValueError("Unknown requisition form or target.")
    if action == "decide":
        state.extend(
            [
                handoffs(case_id),
                histology_work(case_id, lock=lock),
                DiagnosisRevision.objects.filter(case_id=case_id).aggregate(
                    latest=Max("case_sequence")
                ),
            ]
        )
        if clinical:
            from clinical.models import ClinicalResult

            # Each result and correction, and each order cancelled since the page listed them.
            results = ClinicalResult.objects.filter(order__part__case_id=case_id)
            state.append(
                results.aggregate(total=Count("pk"), cancelled=Count("order__cancelled_at"))
            )
    if action in ("contact", "solicit"):
        choices = available_contacts(user, case_id)
        state.append(list(choices.order_by("pk").values_list("pk", "revision")))
    return _digest(state)


def evidence(user, case_id, action, target_id=None, *, file_pk=None):
    """Issue inside the reading that draws the form. Verify under the writer's locks."""
    require_accessioner(user)
    with one_reading():
        state = _state(user, case_id, action, target_id, file_pk=file_pk)
        return signing.TimestampSigner(salt=SALT).sign(state)


def check_evidence(user, shown, case_id, action, target_id=None, *, file_pk=None, lock=True):
    if isinstance(shown, str) and 0 < len(shown) < 256:
        try:
            claim = signing.TimestampSigner(salt=SALT).unsign(shown, max_age=MAX_AGE)
            current = _state(user, case_id, action, target_id, file_pk=file_pk, lock=lock)
            if constant_time_compare(claim, current):
                return
        except (
            signing.BadSignature,
            Case.DoesNotExist,
            Deficiency.DoesNotExist,
            OralRequest.DoesNotExist,
        ):
            pass
    raise ValidationError(STALE, code="changed")
