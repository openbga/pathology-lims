"""Authorized history, form choices and the exact reading a save must match.

Views record access to the case and to historical patients shown. A projection
never gives a template a model with a path to a patient's identifying fields.
"""

from collections import defaultdict
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import connection
from django.db.models import BigIntegerField, BooleanField, Exists, F, Func, OuterRef, Q, Subquery
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from cases.models import Case, Part
from cases.permissions import KEEPER_ROLES
from cases.selectors import case_records
from cases.status import is_closed
from catalog.models import CaseKind
from consultations import material
from core.concurrency import one_reading
from core.lookups import role_holders
from cytology import coverage, gynecology
from histology.models import BLOCK_KINDS, Block, Slide, SlideKind, block_code, slide_code
from referrals import guards
from reports.call_models import COMMUNICATIONS, CallEntry
from reports.call_selectors import available_affiliations
from reports.models import ReportVersion
from requisitions.status import holds
from signout.models import Assignment, DiagnosisRevision
from signout.permissions import TAKE_ROLE, can_take

from .models import Correlation, Entry, Kind, Material, Receipt, Result
from .permissions import permissions, reader

STALE = "This consultation or case changed. Review its current details before recording again."
CALL_FIELDS = (
    "pk",
    "sequence",
    "kind",
    "recorded_at",
    "recorded_by_name",
    "first_recorded_at",
    "speaker_name",
    "recipient_name",
    "occurred_at",
    "method",
    "message",
    "read_back",
)
REVISION_FIELDS = (
    "pk",
    "entry_id",
    "revision",
    "supersedes_id",
    "recorded_at",
    "recorded_by_id",
    "recorded_by_name",
)


def _key(value, model):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise model.DoesNotExist
    return value


def _parts(case_id):
    unavailable = holds(case_id).filter(Q(part=None) | Q(part_id=OuterRef("pk")))
    return Part.objects.filter(case_id=case_id, rejection=None).exclude(Exists(unavailable))


def _case(user, case_id):
    assignment = Assignment.objects.filter(case_id=OuterRef("pk"), replaced_by=None)
    issued = ReportVersion.objects.filter(report__case_id=OuterRef("pk"))
    row = (
        case_records(user)
        .values(
            "pk",
            "number",
            "revision",
            "case_type__revision",
            "patient_id",
            "client_id",
            "site_id",
            "received_at",
            "cancelled_at",
            "is_demonstration",
            boundary_id=Func(
                F("pk"), function="reports_call_boundary", output_field=BigIntegerField()
            ),
            assignment_id=Subquery(assignment.values("pk")[:1]),
            pathologist_id=Subquery(assignment.values("pathologist_id")[:1]),
            issued=Exists(issued),
            eligible=(
                Q(case_type__kind=CaseKind.SURGICAL)
                & ~coverage.workflow()
                & ~gynecology.workflow()
                & ~material.workflow()
            ),
        )
        .get(pk=_key(case_id, Case))
    )
    row.update(permissions(user, row["pathologist_id"]))
    row["open"] = row["eligible"] and not row["issued"] and not row["cancelled_at"]
    row["can_receive"] = (
        row["open"] and (row["can_report"] or row["can_accession"]) and _parts(case_id).exists()
    )
    return row


@one_reading()
def summary(user, case_id):
    case = _case(reader(user), case_id)
    return {
        "eligible": case["eligible"],
        "can_receive": case["can_receive"],
        "count": Entry.objects.filter(case_id=case_id).count(),
    }


def summary_in_reading(user, facts, roles, statuses, *, assigned_to_reader=None):
    """Reuse an authorized case page's reading, including whole-case and part holds.

    Review already knows the direct Pathologist assignment. The case record
    only needs to look it up for a potential recipient without accession access.
    """
    eligible = facts.case_kind == CaseKind.SURGICAL and not (
        facts.cytology_workflow or facts.gynecology_workflow or facts.consultation_workflow
    )
    available = (
        eligible
        and not is_closed(facts.status)
        and any(not (part.rejected or part.holding) for part in statuses.values())
    )
    can_receive = available and bool(roles.intersection(KEEPER_ROLES))
    if available and not can_receive and TAKE_ROLE in roles:
        if assigned_to_reader is None:
            assigned_to_reader = (
                can_take(user)
                and Assignment.objects.filter(
                    case_id=facts.pk, pathologist_id=user.pk, replaced_by=None
                ).exists()
            )
        can_receive = assigned_to_reader
    return {"eligible": eligible, "can_receive": can_receive, "count": facts.intraoperative_count}


@one_reading()
def frozen_block_ids(user, case_id):
    """A historical case can still show its blocks. Only current, nonvoid facts mark them."""
    case = (
        case_records(reader(user))
        .values(
            "patient_id",
            "client_id",
            "site_id",
            boundary_id=Func(
                F("pk"), function="reports_call_boundary", output_field=BigIntegerField()
            ),
        )
        .get(pk=_key(case_id, Case))
    )
    return set(
        Material.objects.filter(
            block__isnull=False,
            result__entry__case_id=case_id,
            result__replacement=None,
            result__receipt__kind=Kind.FROZEN,
            result__receipt__replacement=None,
            result__receipt__voided=False,
            result__receipt__patient_id=case["patient_id"],
            result__receipt__client_id=case["client_id"],
            result__receipt__site_id=case["site_id"],
            result__receipt__boundary_id=case["boundary_id"],
        ).values_list("block_id", flat=True)
    )


def _materials(entry_ids):
    rows = (
        Material.objects.filter(result__entry_id__in=entry_ids)
        .values(
            "result_id",
            "block_id",
            "slide_id",
            "block__number",
            "slide__number",
            "slide__block__number",
            "slide__rejected_at",
            "block__withdrawn_at",
            designator=F("result__entry__part__designator"),
            rejected=F("result__entry__part__rejection__pk"),
            block_out=guards.is_out("block", "block_id"),
            slide_out=guards.is_out("slide", "slide_id"),
        )
        .order_by("block__number", "slide__block__number", "slide__number")
    )
    links = defaultdict(list)
    for row in rows:
        identifier = (
            block_code(row["designator"], row["block__number"])
            if row["block_id"]
            else slide_code(row["designator"], row["slide__block__number"], row["slide__number"])
        )
        status = "Active"
        if row["rejected"]:
            status = "Part rejected"
        elif row["slide__rejected_at"]:
            status = "Rejected"
        elif row["block__withdrawn_at"]:
            status = "Withdrawn"
        elif row["block_out"] or row["slide_out"]:
            status = guards.OUT
        links[row["result_id"]].append(
            {
                "block_id": row["block_id"],
                "slide_id": row["slide_id"],
                "identifier": identifier,
                "status": status,
            }
        )
    return links


@sensitive_variables()
def _reported(case, entry_ids):
    """Call history is a separate grant, even for someone who can see every draft."""
    links = _materials(entry_ids)
    rows = Result.objects.filter(entry_id__in=entry_ids).values(
        *REVISION_FIELDS,
        "receipt_id",
        "assignment_id",
        "preliminary",
        "deferred",
        "reason",
        "call_id",
        reported_at=F("call__occurred_at"),
        speaker_name=F("call__speaker_name"),
        replaced_call=F("call__replacement__pk"),
    )
    selected = {}
    if case["can_log"]:
        calls = CallEntry.objects.filter(case_id=case["pk"], pk__in=[r["call_id"] for r in rows])
        selected = {r["pk"]: r for r in calls.values(*CALL_FIELDS)}
    for row in rows:
        row["call"] = selected.get(row["call_id"])
        if not case["can_log"]:
            del row["call_id"]
        row["call_current"] = row.pop("replaced_call") is None
        row["materials"] = links[row["pk"]]
        yield row


def _group(rows):
    result = defaultdict(list)
    for row in rows:
        result[row["entry_id"]].append(row)
    return result


@sensitive_variables()
def _entries(case, entry_id=None):
    entries = Entry.objects.filter(case_id=case["pk"])
    if entry_id is not None:
        entries = entries.filter(pk=_key(entry_id, Entry))
    drafts = case["can_read_drafts"]
    fields = {
        "designator": F("part__designator"),
        "rejection_id": F("part__rejection__pk"),
        "reported": Exists(Result.objects.filter(entry_id=OuterRef("pk"))),
        "held": Exists(holds(case["pk"]).filter(Q(part=None) | Q(part_id=OuterRef("part_id")))),
    }
    if drafts:
        fields.update(
            current=Func("pk", function="intraoperative_current", output_field=BooleanField()),
            condition=F("part__rejection__decision__condition"),
            disposition=F("part__rejection__decision__disposition"),
            reviewable=Func(
                "pk",
                function="intraoperative_evidence",
                template="%(function)s(%(expressions)s) IS NOT NULL",
                output_field=BooleanField(),
            ),
        )
    rows = list(entries.values("pk", "number", "part_id", **fields))
    keys = [row["pk"] for row in rows]
    receipts = _group(
        Receipt.objects.filter(entry_id__in=keys).values(
            *REVISION_FIELDS,
            "assignment_id",
            "patient_id",
            "site_id",
            "client_id",
            "boundary_id",
            "received_at",
            "received_by_id",
            "received_by_name",
            "kind",
            "voided",
            "case_received_at",
            *(("reason",) if drafts else ()),
        )
    )
    results = _group(_reported(case, keys) if drafts else ())
    reviews = _group(
        Correlation.objects.filter(entry_id__in=keys).values(
            *REVISION_FIELDS,
            "receipt_id",
            "result_id",
            "assignment_id",
            "diagnosis_revision_id",
            "outcome",
            "reason",
        )
        if drafts
        else ()
    )
    for row in rows:
        key = row["pk"]
        receipt = receipts[key][-1]
        result = results[key][-1] if results[key] else None
        earlier = case["boundary_id"] != receipts[key][0]["boundary_id"]
        rejected = row.pop("rejection_id") is not None
        active = case["open"] and not receipt["voided"]
        available = active and not earlier and not row["held"]
        valid_time = case["received_at"] <= receipt["received_at"]
        reviewable = row.pop("reviewable", False)
        row.update(
            receipt=receipt,
            receipts=receipts[key],
            result=result,
            results=results[key],
            correlation=reviews[key][-1] if reviews[key] else None,
            correlations=reviews[key],
            condition=row.get("condition") or "",
            disposition=row.get("disposition") or "",
            rejected=rejected,
            earlier_scope=earlier,
            current=row.get("current", False),
            can_correct=available and case["can_receive"] and not rejected,
            can_void=active
            and (case["can_report"] or (not row["reported"] and case["can_accession"])),
            can_result=available
            and valid_time
            and case["can_report"]
            and (not rejected or row["reported"]),
            can_correlate=available and case["can_review"] and reviewable,
        )
    return rows


@one_reading()
@sensitive_variables()
def history(user, case_id):
    case = _case(reader(user), case_id)
    if not case["eligible"]:
        raise Case.DoesNotExist
    return case, _entries(case)


def _options(entry):
    """An excluded link can be retained on a correction, never newly selected."""
    kind = entry["receipt"]["kind"]
    if kind == Kind.GROSS:
        return [], []
    prior = entry["result"]
    selected = prior["materials"] if prior else []
    part = entry["part_id"]
    blocks = []
    if kind == Kind.FROZEN:
        retained = [m["block_id"] for m in selected if m["block_id"]]
        choices = (
            Block.objects.filter(part_id=part, received=False)
            .exclude(guards.is_out("block"))
            .filter(Q(withdrawn_at=None, part__rejection=None) | Q(pk__in=retained))
        )
        blocks = [
            {"pk": pk, "identifier": block_code(entry["designator"], number)}
            for pk, number in choices.values_list("pk", "number")
        ]
        eligible = Q(block_id__in=[b["pk"] for b in blocks], kind__in=BLOCK_KINDS)
    else:
        eligible = Q(block=None, kind=SlideKind.TOUCH)
    retained = [m["slide_id"] for m in selected if m["slide_id"]]
    choices = (
        Slide.objects.filter(eligible, part_id=part)
        .exclude(guards.is_out("slide"))
        .filter(Q(rejected_at=None, part__rejection=None) | Q(pk__in=retained))
    )
    slides = [
        {
            "pk": pk,
            "block_id": block_id,
            "identifier": slide_code(entry["designator"], block, number),
        }
        for pk, block_id, block, number in choices.order_by("block__number", "number").values_list(
            "pk", "block_id", "block__number", "number"
        )
    ]
    return blocks, slides


def _calls(user, case, entry):
    prior = entry["result"]
    choices = Q(
        speaker__is_active=True,
        speaker__client=None,
        speaker__groups__name="pathologist",
        affiliation__in=available_affiliations(user, case["pk"]),
    )
    if prior:
        choices |= Q(pk=prior["call_id"])
    return list(
        CallEntry.objects.filter(
            choices,
            kind__in=COMMUNICATIONS,
            affiliation__isnull=False,
            replacement=None,
            case_id=case["pk"],
            patient_id=case["patient_id"],
            client_id=case["client_id"],
            site_id=case["site_id"],
            boundary_id=case["boundary_id"],
            occurred_at__gte=entry["receipt"]["received_at"],
        )
        .distinct()
        .values(*CALL_FIELDS)
    )


def _evidence(case_id):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT intraoperative_work(%s)::text,
              (SELECT max(sequence) FROM reports_callentry WHERE case_id = %s),
              (SELECT max(case_sequence) FROM signout_diagnosisrevision WHERE case_id = %s),
              (SELECT count(*) FROM intraoperative_receipt h JOIN intraoperative_entry e
                   ON e.id = h.entry_id WHERE e.case_id = %s),
              (SELECT count(*) FROM intraoperative_result h JOIN intraoperative_entry e
                   ON e.id = h.entry_id WHERE e.case_id = %s),
              (SELECT count(*) FROM intraoperative_correlation h JOIN intraoperative_entry e
                   ON e.id = h.entry_id WHERE e.case_id = %s)
            """,
            [case_id] * 6,
        )
        return cursor.fetchone()


@dataclass(frozen=True, repr=False)
class Review:
    case: dict
    entry: dict | None
    seen: str
    parts: list[dict]
    blocks: list[dict]
    slides: list[dict]
    calls: list[dict]
    diagnosis: dict | None


@one_reading()
@sensitive_variables()
def review(user, case_id, action, entry_id=None):
    """Bind the action to one actor and an exact reading, including changes later undone."""
    user = reader(user)
    case = _case(user, case_id)
    if not case["open"]:
        raise Case.DoesNotExist
    entry = diagnosis = None
    if action == "receive":
        if entry_id is not None:
            raise Entry.DoesNotExist
        if not case["can_receive"]:
            raise PermissionDenied
    elif action in ("correct", "void", "result", "correlate"):
        rows = _entries(case, _key(entry_id, Entry))
        if not rows:
            raise Entry.DoesNotExist
        entry = rows[0]
        if not entry[f"can_{action}"]:
            raise PermissionDenied
    else:
        raise Entry.DoesNotExist

    parts, blocks, slides, calls, staff = [], [], [], [], []
    if action == "receive":
        parts = list(_parts(case_id).order_by("sequence").values("pk", "designator"))
    if action in ("receive", "correct"):
        staff = list(
            role_holders().order_by("pk").values_list("pk", "username", "first_name", "last_name")
        )
    if action == "result":
        blocks, slides = _options(entry)
        calls = _calls(user, case, entry)
    if action == "correlate":
        diagnosis = (
            DiagnosisRevision.objects.filter(
                pk=Func(
                    entry["part_id"],
                    function="intraoperative_draft",
                    output_field=BigIntegerField(),
                )
            )
            .values("pk", "number", "text", "microscopic", "comment", "parts")
            .first()
        )
    state = (
        (user.pk, user.username, user.first_name, user.last_name),
        action,
        case_id,
        entry_id,
        case["revision"],
        case["case_type__revision"],
        case["patient_id"],
        case["client_id"],
        case["site_id"],
        case["boundary_id"],
        case["assignment_id"],
        _evidence(case_id),
        staff,
        parts,
        blocks,
        slides,
        [call["pk"] for call in calls],
        diagnosis and diagnosis["pk"],
    )
    seen = salted_hmac("intraoperative.review", repr(state), algorithm="sha256").hexdigest()
    return Review(case, entry, seen, parts, blocks, slides, calls, diagnosis)
