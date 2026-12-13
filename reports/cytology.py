"""Report-facing cytology facts from an authorized preview or a locked sign-out.

Only the original reads live material. Subsequent issues check the immutable
roster and every correcting signature against the already issued history.
"""

import json
import re
from datetime import UTC

from django.db import connection
from django.views.decorators.debug import sensitive_variables

from cytology.part_models import ADEQUACY_MAX
from cytology.workflow import has_workflow

from .models import VersionKind

FORMAT = "pl.cytology/1"
DIRECT = {"Smear", "Touch preparation", "Cytospin", "Liquid-based preparation"}
CORRECTION = {"corrected_in", "recorder", "recorded_at"}


def hold_material(case_id):
    """After locking the case and parts, before assignments and diagnoses."""
    if not has_workflow(case_id):
        return False
    with connection.cursor() as cursor:
        cursor.execute("SELECT reports_cytology_lock(%s)", [case_id])
    return True


def recorded_at(case_id):
    """Includes superseded entries and work that no longer appears on the report."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT reports_cytology_recorded_at(%s)", [case_id])
        return cursor.fetchone()[0]


def material_history(case_id):
    """A send and a return change the review even when coverage is still current."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT (SELECT count(*) FROM referrals_dispatchrevision r
                    JOIN referrals_dispatch d ON d.id = r.dispatch_id WHERE d.case_id = w.case_id),
                   (SELECT count(*) FROM referrals_returnattempt t
                    JOIN referrals_dispatchline l ON l.id = t.line_id
                    JOIN referrals_dispatch d ON d.id = l.dispatch_id WHERE d.case_id = w.case_id)
            FROM cytology_workflow w WHERE w.case_id = %s
            """,
            [case_id],
        )
        history = cursor.fetchone()
    return {"cytology_material": history} if history else {}


@sensitive_variables()
def project(case_id):
    """The same ordered report fields as the database compares at first issue."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT reports_cytology_projection(case_id)::text FROM cytology_workflow
            WHERE case_id = %s AND cytology_screen_current(case_id)
            """,
            [case_id],
        )
        row = cursor.fetchone()
    return json.loads(row[0]) if row else None


@sensitive_variables()
def review(number, signature):
    return {"version": number, "signer": signature["signer"], "signed_at": signature["signed_at"]}


@sensitive_variables()
def attribute(section, changes, attribution):
    """Only an explicitly changed adequacy gains this issue's attribution."""
    parts = [
        part | attribution if f"Adequacy ({part['designator']})" in changes else part
        for part in section["parts"]
    ]
    return {**section, "parts": parts}


def _number(code, prefix):
    match = re.fullmatch(re.escape(prefix) + r"([1-9][0-9]*)", code)
    if not match:
        raise ValueError
    return int(match[1])


@sensitive_variables()
def _check_preparations(letter, rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError
    previous = (False, 0)
    for row in rows:
        code, kind, slides = row["code"], row["kind"], row["slides"]
        block = kind == "Cell block"
        if (
            row.keys() != {"code", "kind", "slides"}
            or not isinstance(slides, list)
            or (not block and kind not in DIRECT)
            or bool(slides) != block
        ):
            raise ValueError
        order = (block, _number(code, letter if block else letter + "-"))
        if order <= previous:
            raise ValueError
        previous = order
        numbers = [_number(slide, code + "-") for slide in slides]
        if numbers != sorted(set(numbers)):
            raise ValueError


@sensitive_variables()
def _shared_history(report_id, sequence):
    """Read just the original section and last signed correction to each adequacy."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT (content::json -> 'cytology')::text FROM reports_reportversion
            WHERE report_id = %s AND sequence = 1
            """,
            [report_id],
        )
        expected = json.loads(cursor.fetchone()[0])
        cursor.execute(
            """
            SELECT DISTINCT ON (entry.key) entry.key, entry.value, v.number, s.signer_name,
                   v.signed_at
            FROM reports_reportversion v
            JOIN reports_amendmentrevision a ON a.id = v.amendment_revision_id
            JOIN core_signoff s ON s.id = v.signoff_id
            CROSS JOIN LATERAL jsonb_each_text(a.amendment_values) entry
            WHERE v.report_id = %s AND v.sequence <= %s AND entry.key LIKE 'adequacy:%%'
            ORDER BY entry.key, v.sequence DESC
            """,
            [report_id, sequence],
        )
        parts = {"adequacy:" + row["designator"]: row for row in expected["parts"]}
        for key, value, number, signer, instant in cursor:
            parts[key].update(
                adequacy=value,
                corrected_in=number,
                recorder=signer,
                recorded_at=instant.astimezone(UTC).isoformat(timespec="microseconds"),
            )
    return expected


@sensitive_variables()
def check_document(document, target, *, workflow):
    """A frozen, verified report may supply fields only from its original route."""
    if workflow != ("cytology" in document):
        raise ValueError
    if not workflow:
        return
    section = document["cytology"]
    rows = section["parts"]
    active = [part["designator"] for part in document["parts"] if not part.get("rejected")]
    if (
        section.keys() != {"format", "parts", "review"}
        or section["format"] != FORMAT
        or not isinstance(rows, list)
        or not rows
        or [part["designator"] for part in rows] != active
        or type(section["review"]["signer"]["id"]) is not int
    ):
        raise ValueError
    original = target.kind == VersionKind.ORIGINAL
    if original:
        if section["review"] != review(target.number, document["signature"]):
            raise ValueError
    elif section != _shared_history(target.report_id, target.sequence):
        raise ValueError
    for part in rows:
        value = part["adequacy"]
        corrected = not original and "corrected_in" in part
        if (
            part.keys()
            != {"designator", "adequacy", "preparations"} | (CORRECTION if corrected else set())
            or not isinstance(value, str)
            or not value.strip()
            or len(value) > ADEQUACY_MAX
        ):
            raise ValueError
        _check_preparations(part["designator"], part["preparations"])
