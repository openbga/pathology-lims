"""Consultation evidence for a scoped staff review and the much smaller signed section.

Call inside one authorized reading or with the account and case held. Receipt
wording is available only through the separate, recorded reveal route.
"""

import json
import re

from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import OuterRef, Subquery
from django.views.decorators.debug import sensitive_variables

from cases.models import Part
from reports import copies

from .intake import outside_number
from .models import Consultation, ReceiptKind, SourceRevision
from .selectors import intake_evidence

INVALID_PARTY = (
    "Check the referring laboratory, site and pathologist. The recorded affiliation "
    "must be active and cover this order."
)
REVIEW_CHANGED = (
    "The consultation changed or this form is out of date. Nothing was saved. "
    "Review the outside source and material before trying again."
)


def marked(case_id):
    return Consultation.objects.filter(case_id=case_id).exists()


def affiliation():
    """The exact link to hold together with any report copy affiliations."""
    return Subquery(
        SourceRevision.objects.filter(consultation_id=OuterRef("pk"))
        .order_by("-sequence")
        .values("affiliation_id")[:1]
    )


def hold_draft_source(draft_case):
    """Before Case, hold the directory keys of the assigned, reviewable case's latest source."""
    row = (
        SourceRevision.objects.filter(consultation_id__in=draft_case.values("pk"))
        .order_by("-sequence")
        .values_list("pk", "client_id", "site_id", "clinician_id", "affiliation_id")
        .first()
    )
    if row is None:
        return None
    copies.hold_directory(row[1:], ())
    return row[0]


def evidence(reader, case_id, *, held_source=None):
    """Bind corrections even when the operator sees the original wording again."""
    source, lines = intake_evidence(reader, case_id)
    # A correction while waiting for Case can name a different set of directory rows.
    if held_source is not None and source != held_source:
        raise ValidationError(REVIEW_CHANGED, code="stale")
    directory = (
        SourceRevision.objects.filter(pk=source)
        .values_list(
            "affiliation__revision", "client__revision", "site__revision", "clinician__revision"
        )
        .get()
    )
    parts = tuple(
        Part.objects.filter(case_id=case_id).order_by("sequence").values_list("pk", "revision")
    )
    return source, lines, directory, parts


def hold_material(case_id):
    """The case is already locked. Read the parts, blocks and slides in lock order."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT reports_consultation_lock(%s)", [case_id])


def recorded_at(case_id):
    with connection.cursor() as cursor:
        cursor.execute("SELECT reports_consultation_recorded_at(%s)", [case_id])
        return cursor.fetchone()[0]


def valid_party(case_id):
    with connection.cursor() as cursor:
        cursor.execute("SELECT reports_consultation_party(%s) IS NOT NULL", [case_id])
        return cursor.fetchone()[0]


@sensitive_variables()
def project(case_id):
    """Shared by the draft preview, signing review and database guard at first issue."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT reports_consultation_projection(%s)::text", [case_id])
        return json.loads(cursor.fetchone()[0])


_SUFFIX = {
    ReceiptKind.TISSUE.label: "",
    ReceiptKind.BLOCK.label: "[1-9][0-9]*",
    ReceiptKind.SLIDE.label: "(?:[1-9][0-9]*)?-[1-9][0-9]*",
}


def _sequence(value):
    return type(value) is int and value > 0


@sensitive_variables()
def check_document(document, case_id):
    """Validate the frozen section without reading live inventory or party details."""
    if marked(case_id) != ("consultation" in document):
        raise ValueError
    if "consultation" not in document:
        return
    section = document["consultation"]
    try:
        outside_number(section["reference"])
    except ValidationError:
        raise ValueError from None
    groups = section["parts"]
    if (
        section.keys() != {"format", "reference", "source_revision", "parts"}
        or section["format"] != "pl.consultation/1"
        or not _sequence(section["source_revision"])
        or not isinstance(groups, list)
        or not groups
        or [part["designator"] for part in groups] != [p["designator"] for p in document["parts"]]
    ):
        raise ValueError
    seen = set()
    for group, part in zip(groups, document["parts"], strict=True):
        items = group["items"]
        prefix = re.escape(f"{document['case']['number']}-{part['designator']}")
        if group.keys() != {"designator", "items"} or not isinstance(items, list) or not items:
            raise ValueError
        for item in items:
            label = item["identifier"]
            kind = item["kind"]
            status = item["status"]
            if (
                item.keys() != {"identifier", "kind", "status", "revision"}
                or not _sequence(item["revision"])
                or label in seen
                or not re.fullmatch(prefix + _SUFFIX[kind], label)
                or status not in ("Received", "Part rejected", "Rejected", "Withdrawn")
                or (status == "Part rejected") != bool(part.get("rejected"))
                or (status == "Rejected" and kind != ReceiptKind.SLIDE.label)
                or (status == "Withdrawn" and kind != ReceiptKind.BLOCK.label)
            ):
                raise ValueError
            seen.add(label)
