"""Evidence for the draft editor, signing review and retained report.

Call only inside an authorized case reading or with the case held. A public
section contains current reviews only. The ledger, including voids, also binds
the signer when nothing from it will be printed.
"""

import json
import re
from datetime import datetime

from django.db import connection
from django.db.models import BooleanField, Exists, Func, OuterRef, Value
from django.views.decorators.debug import sensitive_variables

from . import selectors
from .models import PRELIMINARY_LIMIT, Entry, Kind, Outcome, Receipt

PENDING = (
    "Check Intraoperative consultations. Each active receipt needs a current communication "
    "and a correlation recorded by the signing pathologist."
)
REVIEW_CHANGED = (
    "The case or its intraoperative consultations changed. Review them before saving again."
)
CORRECTION = {"corrected_in", "recorder", "recorded_at"}
FIELDS = {
    "number",
    "designator",
    "kind",
    "materials",
    "received_at",
    "reported_at",
    "preliminary",
    "deferred",
    "speaker_name",
    "call_sequence",
    "outcome",
    "reviewer",
    "reviewed_at",
}


def marked(case_id):
    return Entry.objects.filter(case_id=case_id).exists()


def has_history(field="pk"):
    """Include voids in every case reading used to prepare a review."""
    return Exists(Entry.objects.filter(case_id=OuterRef(field)))


def evidence(case_id):
    """Bind all immutable revision heads and work, including a change later undone."""
    return selectors._evidence(case_id)


def ready(case_id, signer_id):
    with connection.cursor() as cursor:
        cursor.execute("SELECT intraoperative_ready(%s, %s)", [case_id, signer_id])
        return cursor.fetchone()[0]


def ready_for(signer_id):
    """The same readiness rule in a scoped Case query, true for a case without receipts."""
    return Func(
        "pk", Value(signer_id), function="intraoperative_ready", output_field=BooleanField()
    )


def recorded_at(case_id):
    with connection.cursor() as cursor:
        cursor.execute("SELECT intraoperative_recorded_at(%s)", [case_id])
        return cursor.fetchone()[0]


@sensitive_variables()
def project(case_id):
    """The issue guard compares the same entries and the exact measured instants."""
    from reports.content import local_instant

    with connection.cursor() as cursor:
        cursor.execute("SELECT reports_intraoperative_projection(%s)::text", [case_id])
        raw = cursor.fetchone()[0]
    if raw is None:
        return None
    section = json.loads(raw)
    for entry in section["entries"]:
        for key in ("received_at", "reported_at", "reviewed_at"):
            entry[key] = local_instant(datetime.fromisoformat(entry[key]))
    return section


def _instant(value):
    from reports.content import INSTANT_FORM

    if not re.fullmatch(INSTANT_FORM, value):
        raise ValueError
    return datetime.fromisoformat(value)


def _materials(entry, rejected):
    items = entry["materials"]
    if not isinstance(items, list):
        raise ValueError
    if entry["kind"] == Kind.GROSS:
        if items:
            raise ValueError
        return
    if not items and not entry["deferred"]:
        raise ValueError
    blocks, slides, seen = set(), set(), set()
    for item in items:
        code = item["identifier"]
        match = re.fullmatch(
            re.escape(entry["designator"]) + r"([1-9][0-9]*)?(-[1-9][0-9]*)?", code
        )
        if item.keys() != {"identifier", "status"} or not match or code in seen:
            raise ValueError
        block, slide = match.groups()
        if bool(block) != (entry["kind"] == Kind.FROZEN) or not (block or slide):
            raise ValueError
        if item["status"] not in (
            ("Part rejected",) if rejected else ("Active", "Rejected" if slide else "Withdrawn")
        ):
            raise ValueError
        if block:
            (slides if slide else blocks).add(block)
        seen.add(code)
    if blocks != slides:
        raise ValueError


@sensitive_variables()
def check_document(document, case_id):
    """Verify the frozen roster without consulting today's material or directory."""
    if not marked(case_id):
        if "intraoperative" in document:
            raise ValueError
        return
    receipts = list(
        Receipt.objects.filter(entry__case_id=case_id, replacement=None, voided=False)
        .order_by("entry__number")
        .values_list("entry__number", "entry__part__designator", "kind", "received_at")
    )
    if not receipts and "intraoperative" not in document:
        return
    section = document["intraoperative"]
    entries = section["entries"]
    if (
        section.keys() != {"format", "entries"}
        or section["format"] != "pl.intraoperative/1"
        or not isinstance(entries, list)
        or not entries
    ):
        raise ValueError
    parts = {part["designator"]: part for part in document["parts"]}
    diagnosed = {part for row in document["diagnoses"] for part in row["parts"]}
    signed = _instant(document["signature"]["signed_at"])
    for entry, receipt in zip(entries, receipts, strict=True):
        letter = entry["designator"]
        rejected = parts[letter].get("rejected", False)
        received = _instant(entry["received_at"])
        reported = _instant(entry["reported_at"])
        reviewed = _instant(entry["reviewed_at"])
        if (
            entry.keys() not in (FIELDS, FIELDS | CORRECTION)
            or type(entry["number"]) is not int
            or (entry["number"], letter, entry["kind"], received) != receipt
            or type(entry["call_sequence"]) is not int
            or entry["call_sequence"] < 1
            or type(entry["deferred"]) is not bool
            or not entry["preliminary"].strip()
            or len(entry["preliminary"]) > PRELIMINARY_LIMIT
            or entry["outcome"] not in Outcome.values
            or (letter not in diagnosed and (not rejected or entry["outcome"] != Outcome.DEFERRED))
            or not received <= reported <= signed
            or not received <= reviewed <= signed
            or any(
                not entry[key].strip() or "@" in entry[key] for key in ("speaker_name", "reviewer")
            )
        ):
            raise ValueError
        if "corrected_in" in entry:
            if (
                not entry["recorder"].strip()
                or "@" in entry["recorder"]
                or not entry["corrected_in"].strip()
                or not max(reported, reviewed) <= _instant(entry["recorded_at"]) <= signed
            ):
                raise ValueError
        elif reported > reviewed:
            raise ValueError
        _materials(entry, rejected)
