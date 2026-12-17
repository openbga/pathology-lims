"""Authorized case log projections and the evidence a form carries back.

The patient key is for recording the case read. Display the conversation's frozen
parties, never a current directory record. Only a fresh choice uses the directory.
"""

import json
from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.models import BigIntegerField, Exists, F, Func, OuterRef, Q, Subquery
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.models import User
from cases.models import Case
from cases.permissions import can_accession
from cases.selectors import case_records, readable_cases
from clients.models import ClinicianAffiliation
from core.concurrency import one_reading
from core.lookups import role_holders
from requisitions.selectors import _serving_contacts
from signout.models import Assignment
from signout.permissions import can_take

from . import copies
from .call_models import COMMUNICATIONS, CallEntry, CallKind, CallMethod
from .models import ReportVersion

STALE = "This page is out of date. Check the case and its call log before recording."


def can_log(user):
    """Staff allowed to read the log and record conversations, including by proxy."""
    return (can_take(user) or can_accession(user)) and User.objects.filter(
        pk=user.pk, is_active=True, client_id=None
    ).exists()


def require_logger(user):
    if not can_log(user):
        raise PermissionDenied


def _key(pk, model):
    if type(pk) is not int or not 1 <= pk <= 2**63 - 1:
        raise model.DoesNotExist
    return pk


def _order(user, case_id):
    require_logger(user)
    return readable_cases(user).filter(pk=_key(case_id, Case))


def available_contacts(user, case_id):
    return _serving_contacts(_order(user, case_id))


def available_affiliations(user, case_id):
    """Include a current affiliation on an archived order, but never a different site."""
    order = _order(user, case_id)
    links = ClinicianAffiliation.objects.filter(
        Q(site_id__isnull=True) | Q(site_id__in=order.values("site_id")),
        is_active=True,
        clinician__is_active=True,
        client_id__in=order.values("client_id"),
    )
    return copies.with_names(links, "revision", "clinician__revision").order_by(
        "clinician__family_name", "clinician__given_names", "pk"
    )


def _case(user, case_id, *, records):
    require_logger(user)
    scope = case_records(user) if records else readable_cases(user)
    assignment = Assignment.objects.filter(case_id=OuterRef("pk"), replaced_by__isnull=True)
    issues = ReportVersion.objects.filter(report__case_id=OuterRef("pk")).order_by("-sequence")
    case = scope.values(
        "pk",
        "number",
        "revision",
        "is_demonstration",
        "cancelled_at",
        "received_at",
        "patient_id",
        "client_id",
        "site_id",
        client_name=F("client__name"),
        site_name=F("site__name"),
        client_revision=F("client__revision"),
        site_revision=F("site__revision"),
        boundary_id=Func(F("pk"), function="reports_call_boundary", output_field=BigIntegerField()),
        assignment_id=Subquery(assignment.values("pk")[:1]),
        pathologist_id=Subquery(assignment.values("pathologist_id")[:1]),
        latest_issue_id=Subquery(issues.values("pk")[:1]),
        latest_number=Subquery(issues.values("number")[:1]),
        signed_at=Subquery(issues.values("signed_at")[:1]),
    ).get(pk=_key(case_id, Case))
    case["can_record"] = case["cancelled_at"] is None
    case["can_flag"] = (
        case["can_record"]
        and can_take(user)
        and (case["latest_issue_id"] is not None or case["pathologist_id"] == user.pk)
    )
    return case


def _entries(case):
    answered = CallEntry.objects.filter(
        finding_id=OuterRef("pk"), kind__in=COMMUNICATIONS, replacement__isnull=True
    )
    return (
        CallEntry.objects.filter(case_id=case["pk"])
        .values(
            "pk",
            "sequence",
            "case_id",
            "kind",
            "recorded_by_id",
            "recorded_by_name",
            "recorded_at",
            "patient_id",
            "client_id",
            "site_id",
            "boundary_id",
            "first_sequence",
            "first_recorded_at",
            "first_received_at",
            "supersedes_id",
            "description",
            "finding_id",
            "speaker_id",
            "speaker_name",
            "speaker_has_name",
            "affiliation_id",
            "clinician_id",
            "contact_id",
            "recipient_name",
            "recipient_revision",
            "recipient_site_id",
            "affiliation_revision",
            "method",
            "occurred_at",
            "message",
            "read_back",
            "reason",
            prior_sequence=F("supersedes__sequence"),
            replaced_by=F("replacement__sequence"),
            finding_sequence=F("finding__sequence"),
            finding_time=F("finding__recorded_at"),
            answered=Exists(answered),
        )
        .order_by("sequence")
    )


@sensitive_variables()
def _present(case, entry):
    current = entry["replaced_by"] is None
    raised = current and entry["kind"] == CallKind.RAISED
    effective = current and entry["kind"] in COMMUNICATIONS
    earlier = entry["boundary_id"] != case["boundary_id"]
    entry.update(
        kind_label=CallKind(entry["kind"]).label,
        method_label=CallMethod(entry["method"]).label if entry["method"] else "",
        earlier_scope=earlier,
        outstanding=case["can_record"] and raised and not entry["answered"],
        can_retract=case["can_flag"] and raised,
        can_correct=case["can_record"] and effective and not earlier,
        can_void=case["can_record"] and effective,
    )
    return entry


@one_reading()
@sensitive_variables()
def call_history(user, case_id):
    case = _case(user, case_id, records=True)
    return case, [_present(case, row) for row in _entries(case)]


@dataclass(frozen=True, repr=False)
class CallReview:
    case: dict
    prior: dict | None
    findings: list[dict]
    has_recipients: bool
    seen: str
    next_sequence: int
    last_recorded_at: datetime | None


def _head(case_id):
    return CallEntry.objects.filter(case_id=case_id).order_by("-sequence").values_list(
        "sequence", "recorded_at"
    ).first() or (0, None)


@one_reading()
@sensitive_variables()
def call_review(user, case_id, action, target_id=None):
    """Bind one action to the exact case, assignment, latest issue, log and choices."""
    case = _case(user, case_id, records=False)
    if action in ("raise", "retract") and not case["can_flag"]:
        raise PermissionDenied("Only the case's pathologist can change a significant finding.")
    prior = None
    if action in ("retract", "correct", "void"):
        row = _entries(case).get(pk=_key(target_id, CallEntry))
        prior = _present(case, row)
        if not prior[f"can_{action}"]:
            raise CallEntry.DoesNotExist
    elif action not in ("raise", "record") or target_id is not None:
        raise CallEntry.DoesNotExist
    findings = []
    contacts, links, speakers = [], [], []
    if action in ("record", "correct"):
        if action == "record":
            raised = _entries(case).filter(
                kind=CallKind.RAISED, replacement__isnull=True, boundary_id=case["boundary_id"]
            )
            findings = [_present(case, row) for row in raised]
        contacts = list(
            available_contacts(user, case_id).order_by("pk").values_list("pk", "revision")
        )
        links = list(
            available_affiliations(user, case_id)
            .order_by("pk")
            .values_list("pk", "revision", "clinician__revision")
        )
        # Accounts have no revision counter. A name change must not silently
        # substitute the name which will be printed for a selected speaker.
        speakers = list(
            role_holders().order_by("pk").values_list("pk", "username", "first_name", "last_name")
        )
    sequence, at = _head(case_id)
    evidence = (
        user.pk,
        action,
        target_id,
        case_id,
        case["revision"],
        case["patient_id"],
        case["assignment_id"],
        case["latest_issue_id"],
        case["boundary_id"],
        case["client_id"],
        case["client_revision"],
        case["site_id"],
        case["site_revision"],
        sequence,
        contacts,
        links,
        speakers,
    )
    seen = salted_hmac("reports.call_log", json.dumps(evidence), algorithm="sha256").hexdigest()
    return CallReview(case, prior, findings, bool(contacts or links), seen, sequence + 1, at)


def check_seen(seen, expected):
    if (
        not isinstance(seen, str)
        or len(seen) != 64
        or not seen.isascii()
        or not constant_time_compare(seen, expected)
    ):
        raise ValidationError(STALE, code="changed")


@dataclass(frozen=True, repr=False)
class PrintableCalls:
    sequence: int
    recorded_at: datetime | None
    entries: list[dict]


@one_reading()
@sensitive_variables()
def printable_calls(case_id):
    """Internal to report assembly, on an already authorized case.

    The preview uses one reading. Issuance repeats it under the case lock. The
    head covers even a void, a retraction or a change undone before signature.
    No directory names, endpoints or flag descriptions are fetched here.
    """
    sequence, at = _head(_key(case_id, Case))
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT occurred_at, method, speaker_name, recipient_name, message, read_back
            FROM reports_printable_calls(%s) ORDER BY occurred_at, first_sequence
            """,
            [case_id],
        )
        fields = [item.name for item in cursor.description]
        rows = [dict(zip(fields, row, strict=True)) for row in cursor.fetchall()]
    return PrintableCalls(sequence, at, rows)
