"""Reads of coded part sites and diagnoses: a case's codes as its Coding page shows them, and the
diagnosis drafts of open cases that have no code yet.

A code chosen for a diagnosis says what the draft says, so it is read only by those who read the
drafts (signout.permissions.DRAFT_READERS); every staff role reads a part's site codes, as it
reads the part.
"""

from dataclasses import dataclass

from django.db.models import Exists, OuterRef, Q

from cases.models import Part
from cases.selectors import open_cases, part_rows
from signout.models import Assignment, Diagnosis, DiagnosisPart
from signout.selectors import case_drafts, require_draft_reader

from .models import CodedValue

# A code in force: not removed, and, for a diagnosis's code, its draft still in force. A removed
# draft keeps the codes it had, in its history, but they code nothing any more.
IN_FORCE = Q(removed_at=None) & (Q(diagnosis__isnull=True) | Q(diagnosis__removed_at__isnull=True))


def _name(first, last, username):
    return " ".join(part for part in (first, last) if part) or (username or "")


@dataclass(frozen=True)
class CodeRow:
    """A coded value as the Coding page shows it, in force or removed."""

    pk: int
    part_pk: int | None
    diagnosis_pk: int | None
    diagnosis_revision: int | None
    system_name: str
    version: str
    code: str
    display: str
    added_at: object
    added_by: str
    removed_at: object
    removed_by: str
    removal_reason: str

    @property
    def in_force(self):
        return self.removed_at is None


def _rows(queryset):
    rows = []
    for row in queryset.order_by("added_at", "pk").values(
        "pk",
        "part_id",
        "diagnosis_id",
        "diagnosis_revision",
        "system_name",
        "version",
        "code",
        "display",
        "added_at",
        "added_by__first_name",
        "added_by__last_name",
        "added_by__username",
        "removed_at",
        "removed_by__first_name",
        "removed_by__last_name",
        "removed_by__username",
        "removal_reason",
    ):
        rows.append(
            CodeRow(
                pk=row["pk"],
                part_pk=row["part_id"],
                diagnosis_pk=row["diagnosis_id"],
                diagnosis_revision=row["diagnosis_revision"],
                system_name=row["system_name"],
                version=row["version"],
                code=row["code"],
                display=row["display"],
                added_at=row["added_at"],
                added_by=_name(
                    row["added_by__first_name"],
                    row["added_by__last_name"],
                    row["added_by__username"],
                ),
                removed_at=row["removed_at"],
                removed_by=_name(
                    row["removed_by__first_name"],
                    row["removed_by__last_name"],
                    row["removed_by__username"],
                ),
                removal_reason=row["removal_reason"],
            )
        )
    return rows


def _rejected(parts):
    """The ids of `parts` (PartRow) that were rejected (requisitions.RejectedPart): excluded from
    new work, so their site takes no new code."""
    return set(
        Part.objects.filter(
            pk__in=[part.pk for part in parts], rejection__isnull=False
        ).values_list("pk", flat=True)
    )


def case_coding(user, case_id, read_drafts):
    """Case `case_id`'s parts and, for those who read drafts (`read_drafts`), its drafts in force,
    each with its codes in force; and the history of the codes the reader may see, oldest
    first."""
    parts = part_rows(user, case_id)
    rejected = _rejected(parts)
    drafts = case_drafts(user, case_id) if read_drafts else None
    values = CodedValue.objects.filter(case_id=case_id)
    if not read_drafts:
        values = values.filter(part__isnull=False)
    rows = _rows(values)
    in_force = [row for row in rows if row.in_force]
    letters = {part.pk: part.designator for part in parts}

    def target(row):
        if row.part_pk:
            return f"part {letters.get(row.part_pk, '')} site"
        return f"the diagnosis (revision {row.diagnosis_revision})"

    history = [
        {"title": f"{row.code} added to {target(row)}", "at": row.added_at, "by": row.added_by}
        for row in rows
    ] + [
        {
            "title": f"{row.code} removed from {target(row)}",
            "at": row.removed_at,
            "by": row.removed_by,
            "reason": row.removal_reason,
        }
        for row in rows
        if not row.in_force
    ]
    history.sort(key=lambda entry: entry["at"])
    return {
        "parts": [
            {
                "part": part,
                "rejected": part.pk in rejected,
                "codes": [row for row in in_force if row.part_pk == part.pk],
            }
            for part in parts
        ],
        "drafts": None
        if drafts is None
        else [
            {
                "draft": draft,
                "codes": [row for row in in_force if row.diagnosis_pk == draft.pk],
            }
            for draft in drafts
        ],
        "history": history,
    }


def coded_target(user, case_id, *, part_id=None, diagnosis_id=None):
    """The part (a PartRow) or the draft in force (a DraftRow, for draft readers) of case
    `case_id` that a code would be chosen for, or None."""
    if part_id is not None:
        part = next((part for part in part_rows(user, case_id) if part.pk == part_id), None)
        return None if part is None or _rejected([part]) else part
    return next((draft for draft in case_drafts(user, case_id) if draft.pk == diagnosis_id), None)


def coded_value(user, case_id, value_id, read_drafts):
    """A code in force of case `case_id` the reader may see, as a CodeRow, or None."""
    values = CodedValue.objects.filter(
        case_id__in=open_cases(user), case_id=case_id, pk=value_id, removed_at=None
    ).filter(IN_FORCE)
    if not read_drafts:
        values = values.filter(part__isnull=False)
    rows = _rows(values)
    return rows[0] if rows else None


def uncoded_diagnoses(user):
    """Diagnosis drafts in force of open cases with no code in force, as rows for the list (for
    draft readers)."""
    require_draft_reader(user)
    return (
        Diagnosis.objects.filter(case_id__in=open_cases(user), removed_at__isnull=True)
        .filter(~Exists(CodedValue.objects.filter(diagnosis=OuterRef("pk"), removed_at=None)))
        .values("pk", "case_id", "case__number", "revision", "updated_at", "case__received_at")
    )


@dataclass(frozen=True)
class UncodedRow:
    pk: int
    case_pk: int
    number: str
    parts: str
    revision: int
    updated_at: object
    received_at: object
    pathologist: str


def present_uncoded(rows):
    """One page of uncoded_diagnoses as UncodedRow: the parts each draft covers and the case's
    pathologist, read for the page's rows only (two queries)."""
    rows = list(rows)
    letters = {}
    for link in (
        DiagnosisPart.objects.filter(
            diagnosis_id__in=[row["pk"] for row in rows],
            released_at__isnull=True,
            part__rejection__isnull=True,  # as signout.selectors shows a draft's parts
        )
        .order_by("part__sequence")
        .values("diagnosis_id", "part__designator")
    ):
        letters.setdefault(link["diagnosis_id"], []).append(link["part__designator"])
    pathologists = {
        found["case_id"]: _name(
            found["pathologist__first_name"],
            found["pathologist__last_name"],
            found["pathologist__username"],
        )
        for found in Assignment.objects.filter(
            case_id__in={row["case_id"] for row in rows}, replaced_by__isnull=True
        ).values(
            "case_id", "pathologist__first_name", "pathologist__last_name", "pathologist__username"
        )
    }
    return [
        UncodedRow(
            pk=row["pk"],
            case_pk=row["case_id"],
            number=row["case__number"],
            parts=", ".join(letters.get(row["pk"], [])),
            revision=row["revision"],
            updated_at=row["updated_at"],
            received_at=row["case__received_at"],
            pathologist=pathologists.get(row["case_id"], ""),
        )
        for row in rows
    ]
