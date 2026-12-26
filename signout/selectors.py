"""Reads of case assignments for the worklist, the unassigned list, a case's review page and the
items built on them (the dashboards count through these).

Every read starts from cases.selectors.readable_cases(user), so a list and anything that counts it
see the same cases, and a portal or role-less account is refused (PermissionDenied). Who may open
the worklist and the unassigned list is the views' check (signout.permissions.LIST_ROLES).

The lists show cases at Ready for review, Further work, or a stage before Ready for review
(Accessioned, At grossing, In histology). Later stages take a case off both lists. Each list has
three groups, in this order:

- READY: the status Ready for review (histology.status);
- WAITING: the status Further work (further_work.status);
- HISTOLOGY: "still in histology", any stage before Ready for review.

For a caller in another app:

- worklist_cases(user, pathologist_id, group=None) -> Case queryset: the open cases whose current
  assignment is to that pathologist. The list: reverse("signout:worklist") with
  ?pathologist=<id>&group=<READY|WAITING|HISTOLOGY> (omit the pathologist for your own list).
- unassigned_cases(user, group=None) -> Case queryset: the open cases that need a pathologist (see
  below). The list: reverse("signout:unassigned") with ?group=<READY|WAITING|HISTOLOGY>.
- current_assignment(user, case_id) -> AssignmentFacts or None; assignment_history(user, case_id).
- pathologists() -> the accounts a case may be assigned to now.
- Diagnosis drafts: draft_coverage(user, case_id) -> which parts the drafts in force cover, for
  any reader of the case (no wording is read); case_drafts(user, case_id), draft_history(user,
  case_id) and draft_removal(user, case_id, diagnosis_id) -> their wording, for
  signout.permissions.DRAFT_READERS only (PermissionDenied otherwise).

A case that needs a pathologist. An assignment is a stored fact and stays what it says: a
pathologist who is later deactivated or loses the Pathologist role is still the one the case was
assigned to, and the case stays on that pathologist's worklist (which a supervisor can open). So
that such a case does not wait unseen, it is also on the unassigned list, which holds every open
case with no current assignment and every open case whose current pathologist cannot take cases
now (their account is inactive, or they no longer hold the Pathologist role). The list says which,
and the case leaves it when it is reassigned. "Unassigned cases ready for review" counts the same
rows (unassigned_cases(user, READY)).

Patient information. Rows carry the case number, the patient's number, the sex and the
collection-year age range the case copied, and the patient's id for a reveal button (the
patient's name is revealed one row at a time by patients:reveal, for holders of Can view patient
information, which notes each reveal). No marked field is read here.
"""

from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.db.models import (
    Case as Conditional,
)
from django.db.models import (
    Count,
    Exists,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
    Window,
)
from django.db.models.functions import RowNumber
from django.utils import timezone

from accounts.roles import require_role
from cases.days import laboratory_date
from cases.selectors import case_records, open_cases, readable_cases
from cases.status import STAGES, label_of, status_expression
from catalog.models import CaseKind
from consultations import selectors as consultation
from core import access
from core.models import AccessKind
from cytology.parts import part_records
from cytology.permissions import can_review
from cytology.screening import preparations
from further_work.status import FURTHER_WORK, FURTHER_WORK_LABEL
from histology.selectors import case_slides
from histology.status import READY_FOR_REVIEW, open_send_backs
from patients.ages import age_range
from requisitions.status import holds

from .models import Assignment
from .permissions import DRAFT_READERS, TAKE_ROLE

READY = "ready"
WAITING = FURTHER_WORK
HISTOLOGY = "histology"
GROUPS = {READY: "Ready for review", WAITING: FURTHER_WORK_LABEL, HISTOLOGY: "Still in histology"}

NOT_ASSIGNED = "none"
INACTIVE = "inactive"
NOT_PATHOLOGIST = "not_pathologist"


def stages_before_ready():
    """The status codes registered before Ready for review, read when asked (a later app may
    register stages)."""
    codes = [stage.code for stage in STAGES]
    return codes[: codes.index(READY_FOR_REVIEW)]


def review_stages():
    """The stages where assignment and diagnosis drafting remain open."""
    return (*stages_before_ready(), READY_FOR_REVIEW, FURTHER_WORK)


def narrow_to_group(queryset, group):
    """Limit a queryset with an annotated status to a worklist group."""
    if group == READY:
        return queryset.filter(status=READY_FOR_REVIEW)
    if group == WAITING:
        return queryset.filter(status=FURTHER_WORK)
    if group == HISTOLOGY:
        return queryset.filter(status__in=stages_before_ready())
    raise ValueError(f"Unknown group {group!r}.")


def _open(queryset, group):
    """Limit cases to the stages open for review and annotate their queue rank."""
    queryset = queryset.annotate(status=status_expression())
    queryset = (
        queryset.filter(status__in=review_stages())
        if group is None
        else narrow_to_group(queryset, group)
    )
    return queryset.annotate(
        group_rank=Conditional(
            When(status=READY_FOR_REVIEW, then=Value(0)),
            When(status=FURTHER_WORK, then=Value(1)),
            default=Value(2),
            output_field=IntegerField(),
        )
    )


def _current(case=None):
    """Current assignments (no later one replaces them) of the outer case, or of `case`."""
    case = OuterRef("pk") if case is None else case
    return Assignment.objects.filter(case_id=case, replaced_by__isnull=True)


def pathologists():
    """Accounts a case may be assigned to now: active laboratory accounts that hold the
    Pathologist role themselves (signout.permissions)."""
    return (
        get_user_model()
        .objects.filter(is_active=True, client__isnull=True, groups__name=TAKE_ROLE)
        .distinct()
    )


def _able(user_ref):
    """On a row naming an account (`user_ref`, an OuterRef): that account may be given cases now."""
    return Exists(pathologists().filter(pk=user_ref))


def _cases(user):
    """The open cases `user` may read (cases.selectors.open_cases): the worklist's, Unassigned
    cases' and their figures' records, before their own stage groups. A clinical case waits for no
    pathologist."""
    from cases.models import Case

    return Case.objects.filter(pk__in=open_cases(user)).exclude(case_type__kind=CaseKind.CLINICAL)


def worklist_cases(user, pathologist_id, group=None):
    """Open cases (of `group`) whose current assignment is to account `pathologist_id`."""
    mine = _current().filter(pathologist_id=pathologist_id)
    return _open(_cases(user).filter(Exists(mine)), group)


def unassigned_cases(user, group=None):
    """Open cases (of `group`) with no current assignment, or whose current pathologist cannot be
    given cases now (the module docstring)."""
    held = _current().filter(_able(OuterRef("pathologist_id")))
    return _open(_cases(user).filter(~Exists(held)), group)


# --- List rows ----------------------------------------------------------------------------------

ROW_COLUMNS = {
    "case_pk": F("pk"),
    "case_number": F("number"),
    "case_is_demonstration": F("is_demonstration"),
    "type_name": F("case_type__name"),
    "patient_pk": F("patient_id"),
    "patient_number": F("patient__number"),
    "patient_is_demonstration": F("patient__is_demonstration"),
    "client_name": F("client__name"),
    "priority_name": F("priority__name"),
    "received": F("received_at"),
    # What the case's due date is worked out from (cases.turnaround).
    "due_type_id": F("case_type_id"),
    "due_priority_id": F("priority_id"),
    "due_collected_on": F("collected_on"),
}


def _rows(queryset):
    return queryset.annotate(
        part_count=Count("parts", distinct=True),
        assignment_pk=Subquery(_current().values("pk")[:1]),
        holding=Exists(holds(OuterRef("pk"))),
        queue_rank=Window(
            RowNumber(),
            order_by=[
                F("group_rank").asc(),
                F("priority__position").asc(),
                F("received_at").asc(),
                F("pk").asc(),
            ],
        ),
    ).values(
        "status",
        "group_rank",
        "part_count",
        "assignment_pk",
        "holding",
        "queue_rank",
        "sex_label",
        "age_range_upper_years",
        "age_estimated",
        **ROW_COLUMNS,
    )


def worklist_rows(user, pathologist_id, group=None):
    return _rows(worklist_cases(user, pathologist_id, group))


def unassigned_rows(user, group=None):
    return _rows(unassigned_cases(user, group))


def _name(first, last, username):
    return " ".join(part for part in (first, last) if part) or username


def present_rows(rows):
    """A page of list rows as the templates show them: the age range, the status and group words,
    the days since receipt (laboratory days), the due date (cases.turnaround), and the case's
    current assignment: who, and why the case needs a pathologist when it is on the unassigned
    list. One query for the page, and the turnaround calendar's two."""
    rows = list(rows)
    ids = [row["assignment_pk"] for row in rows if row["assignment_pk"]]
    able = pathologists().filter(pk=OuterRef("pathologist_id"))
    assigned = {
        found["pk"]: found
        for found in Assignment.objects.filter(pk__in=ids)
        .annotate(able=Exists(able))
        .values(
            "pk",
            "able",
            "pathologist__first_name",
            "pathologist__last_name",
            "pathologist__username",
            "pathologist__is_active",
        )
    }
    today = laboratory_date(timezone.now())
    shown = []
    for row in rows:
        found = assigned.get(row["assignment_pk"])
        if found is None:
            state, name = NOT_ASSIGNED, ""
        else:
            name = _name(
                found["pathologist__first_name"],
                found["pathologist__last_name"],
                found["pathologist__username"],
            )
            if found["able"]:
                state = ""
            elif not found["pathologist__is_active"]:
                state = INACTIVE
            else:
                state = NOT_PATHOLOGIST
        shown.append(
            {
                **{
                    key: value
                    for key, value in row.items()
                    if key not in ("age_range_upper_years", "age_estimated")
                },
                "age": age_range(row["age_range_upper_years"], row["age_estimated"]),
                "status_label": label_of(row["status"]),
                "group": tuple(GROUPS)[row["group_rank"]],
                "days": (today - laboratory_date(row["received"])).days,
                "case_pk_text": str(row["case_pk"]),
                "pathologist": name,
                "needs": state,
            }
        )
    from cases.turnaround import with_due

    return with_due(shown)


# --- One case -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class AssignmentFacts:
    """One assignment of a case as the review page shows it."""

    pk: int
    sequence: int
    pathologist_pk: int
    pathologist: str
    pathologist_active: bool
    pathologist_able: bool
    assigned_by: str
    taken: bool
    assigned_at: object
    reason: str
    current: bool


def assignment_history(user, case_id, records=False):
    """The assignments of case `case_id` (one the reader may open), oldest first; of a cancelled
    case too with `records` (cases.selectors.case_records)."""
    able = pathologists().filter(pk=OuterRef("pathologist_id"))
    scope = case_records(user) if records else readable_cases(user)
    rows = (
        Assignment.objects.filter(case__in=scope.filter(pk=case_id))
        .annotate(
            able=Exists(able), current=~Exists(Assignment.objects.filter(replaces=OuterRef("pk")))
        )
        .order_by("sequence")
        .values(
            "pk",
            "sequence",
            "pathologist_id",
            "pathologist__first_name",
            "pathologist__last_name",
            "pathologist__username",
            "pathologist__is_active",
            "able",
            "assigned_by_id",
            "assigned_by__first_name",
            "assigned_by__last_name",
            "assigned_by__username",
            "assigned_at",
            "reason",
            "current",
        )
    )
    return [
        AssignmentFacts(
            pk=row["pk"],
            sequence=row["sequence"],
            pathologist_pk=row["pathologist_id"],
            pathologist=_name(
                row["pathologist__first_name"],
                row["pathologist__last_name"],
                row["pathologist__username"],
            ),
            pathologist_active=row["pathologist__is_active"],
            pathologist_able=row["able"],
            assigned_by=_name(
                row["assigned_by__first_name"],
                row["assigned_by__last_name"],
                row["assigned_by__username"],
            ),
            taken=row["pathologist_id"] == row["assigned_by_id"],
            assigned_at=row["assigned_at"],
            reason=row["reason"],
            current=row["current"],
        )
        for row in rows
    ]


def current_of(history):
    """The current assignment in an assignment_history(), or None."""
    return next((row for row in history if row.current), None)


def current_assignment(user, case_id):
    return current_of(assignment_history(user, case_id))


def is_open(user, case_id):
    """Whether case `case_id` remains open for review, assignment and drafting."""
    return _open(_cases(user).filter(pk=case_id), None).exists()


def pathologist_label(user):
    return _name(user.first_name, user.last_name, user.username)


def worklist_pathologists():
    """Accounts whose worklist those who assign may open: today's pathologists, and anyone who is
    still the current pathologist of an open case (so a case assigned to someone who left is
    never out of reach). A case past review no longer counts."""
    from cases.models import Case

    open_cases = _open(Case.objects.all(), None).values("pk")
    held = Assignment.objects.filter(replaced_by__isnull=True, case_id__in=open_cases).values(
        "pathologist_id"
    )
    return (
        get_user_model()
        .objects.filter(Q(pk__in=pathologists().values("pk")) | Q(pk__in=held))
        .order_by("first_name", "last_name", "username", "pk")
    )


# --- Diagnosis drafts ---------------------------------------------------------------------------


def consultation_review(request, reader, facts):
    """Show the original and current transcription, each with its own history read.

    The receipt links use local numbers only. The existing protected receipt page
    handles confirmation and records a separate access for each value revealed.
    """
    if not facts.consultation_workflow:
        return None
    require_draft_reader(reader)
    sources = (
        consultation.source_revisions(reader, facts.pk)
        .select_related(None)
        .only("pk", "diagnosis", "sequence")
    )
    original = sources.first()
    current = sources.last()
    for row in (original,) if original == current else (original, current):
        access.note(request, AccessKind.HISTORY, target=row, patient_id=facts.patient_pk)
    return {
        "client": facts.client,
        "site": facts.site,
        "clinician": facts.clinician,
        "reference": facts.submitter_reference,
        "original": original.diagnosis,
        "corrected": current.diagnosis if original != current else None,
        "items": [
            {
                "pk": line.pk,
                "label": line.label,
                "kind": line.get_kind_display(),
                "revision": line.revision_sequence,
                "unmarked": line.unmarked,
            }
            for line in consultation.receipt_lines(reader, facts.pk)
        ],
    }


def cytology_review(reader, facts, *, slides=None):
    """Staff-only context for the scoped case, within the caller's single, noted reading.

    Keep screening history, reasons for changes and action tokens off these pages. A preparation
    can have an attributed current screening only while the reviewed roster still matches.
    """
    if not facts.cytology_workflow or not can_review(reader):
        return None
    parts = {
        part.part_id: {
            "designator": part.designator,
            "source": part.site_text,
            "adequacy": part.current.adequacy if part.current else "",
            "preparations": [],
        }
        for part in part_records(reader, facts.pk)
        if not part.rejected
    }
    rows = preparations(reader, facts.pk)
    if slides is None:
        slides = case_slides(reader, facts.pk)
    replaced = {slide.pk: slide.replaced_by for slide in slides if slide.replaced_by}
    excluded = []
    for row in rows:
        if not row.active:
            excluded.append(
                {
                    "code": row.code,
                    "status": row.status,
                    "replacement": replaced.get(row.slide_id),
                    "reasons": row.reasons,
                }
            )
            continue
        current = row.current
        parts[row.part_id]["preparations"].append(
            {
                "code": row.code,
                "kind": row.kind_label,
                "slides": row.slides if row.block_id else (),
                "status": row.status,
                "pending": row.pending,
                "reasons": row.reasons if row.pending else (),
                "current": current is not None,
                "recorder": current.recorder if current else "",
                "recorded_at": current.recorded_at if current else None,
                "notes": current.notes if current else "",
            }
        )
    return {
        "parts": tuple(parts.values()),
        "excluded": excluded,
        "pending": sum(row.pending for row in rows),
        "sent_back": open_send_backs(facts.pk).exists(),
    }


@dataclass(frozen=True)
class DraftCover:
    """A diagnosis draft in force as every reader of the case may learn of it: which parts it
    covers. Nothing of its wording, nor how often or when it was saved (DraftRow adds those)."""

    pk: int
    part_pks: tuple
    parts: str  # "A, B"
    first_sequence: int

    @property
    def parts_phrase(self):
        """ "part A" or "parts A, B"."""
        return f"part{'s' if len(self.part_pks) != 1 else ''} {self.parts}"


@dataclass(frozen=True)
class DraftRow(DraftCover):
    """A diagnosis draft in force, as the review page, the editor and the report preview show it
    to those who read drafts."""

    revision: int
    text: str
    microscopic: str
    comment: str
    updated_at: object
    updated_by: str


def require_draft_reader(user):
    """Draft wording is read by signout.permissions.DRAFT_READERS only (PermissionDenied)."""
    require_role(user, *DRAFT_READERS)


WORDING = (
    "text",
    "microscopic",
    "comment",
    "updated_at",
    "updated_by__first_name",
    "updated_by__last_name",
    "updated_by__username",
)


def _drafts(user, case_id, wording):
    from .models import Diagnosis, DiagnosisPart

    drafts = list(
        Diagnosis.objects.filter(
            case__in=readable_cases(user).filter(pk=case_id), removed_at__isnull=True
        ).values("pk", *(("revision", *WORDING) if wording else ()))
    )
    links = {}
    for link in (
        DiagnosisPart.objects.filter(
            diagnosis_id__in=[row["pk"] for row in drafts],
            released_at__isnull=True,
            part__rejection__isnull=True,
        )
        .order_by("part__sequence")
        .values("diagnosis_id", "part_id", "part__designator", "part__sequence")
    ):
        links.setdefault(link["diagnosis_id"], []).append(link)
    rows = []
    for row in drafts:
        covered = links.get(row["pk"], [])
        cover = {
            "pk": row["pk"],
            "part_pks": tuple(link["part_id"] for link in covered),
            "parts": ", ".join(link["part__designator"] for link in covered),
            "first_sequence": min((link["part__sequence"] for link in covered), default=10**6),
        }
        if not wording:
            rows.append(DraftCover(**cover))
            continue
        rows.append(
            DraftRow(
                **cover,
                revision=row["revision"],
                text=row["text"],
                microscopic=row["microscopic"],
                comment=row["comment"],
                updated_at=row["updated_at"],
                updated_by=_name(
                    row["updated_by__first_name"],
                    row["updated_by__last_name"],
                    row["updated_by__username"],
                ),
            )
        )
    return sorted(rows, key=lambda row: (row.first_sequence, row.pk))


def draft_coverage(user, case_id):
    """The drafts in force of case `case_id` (one the reader may open) as DraftCover rows, in the
    order of the first part each covers: what a reader who may not read drafts learns (that a
    draft exists, and which parts are covered). No column of their wording is read."""
    return _drafts(user, case_id, wording=False)


def case_drafts(user, case_id):
    """The drafts in force of case `case_id` (one the reader may open), with their wording, in the
    order of the first part each covers. For draft readers only (require_draft_reader)."""
    require_draft_reader(user)
    return _drafts(user, case_id, wording=True)


@dataclass(frozen=True)
class DraftRemoval:
    """A removed draft as its removal left it: the parts it covered until then, and who removed it
    when."""

    pk: int
    parts: str
    revision: int
    removed_at: object
    removed_by: str


def draft_exists(user, case_id, diagnosis_id):
    """Whether case `case_id` (a cancelled one too: its record) has the draft `diagnosis_id`, in
    force or removed: the address of a draft that does not exist answers as missing."""
    from .models import Diagnosis

    return Diagnosis.objects.filter(
        case__in=case_records(user).filter(pk=case_id), pk=diagnosis_id
    ).exists()


def draft_removal(user, case_id, diagnosis_id):
    """The removal of draft `diagnosis_id` of case `case_id`, or None when it is not a removed
    draft of that case. For draft readers only (require_draft_reader)."""
    from .models import DiagnosisRevision

    require_draft_reader(user)
    row = (
        DiagnosisRevision.objects.filter(
            diagnosis_id=diagnosis_id,
            diagnosis__case__in=readable_cases(user).filter(pk=case_id),
            removed=True,
        )
        .values(
            "parts",
            "number",
            "saved_at",
            "saved_by__first_name",
            "saved_by__last_name",
            "saved_by__username",
        )
        .first()
    )
    if row is None:
        return None
    return DraftRemoval(
        pk=diagnosis_id,
        parts=row["parts"],
        revision=row["number"],
        removed_at=row["saved_at"],
        removed_by=_name(
            row["saved_by__first_name"], row["saved_by__last_name"], row["saved_by__username"]
        ),
    )


@dataclass(frozen=True)
class DraftRevisionRow:
    diagnosis_pk: int
    number: int
    parts: str
    text: str
    microscopic: str
    comment: str
    removed: bool
    saved_at: object
    saved_by: str

    @property
    def number_text(self):
        return str(self.number)

    @property
    def parts_phrase(self):
        """ "part A" or "parts A, B"."""
        return f"part{'s' if ', ' in self.parts else ''} {self.parts}"


def draft_history(user, case_id):
    """Every revision of every draft of case `case_id`, oldest first: in the order the saves were
    made under the case's lock (DiagnosisRevision.case_sequence), whatever their times say, so a
    removal comes before the draft that reuses its parts even in one instant. For draft readers
    only (require_draft_reader)."""
    from .models import DiagnosisRevision

    require_draft_reader(user)
    return [
        DraftRevisionRow(
            diagnosis_pk=row["diagnosis_id"],
            number=row["number"],
            parts=row["parts"],
            text=row["text"],
            microscopic=row["microscopic"],
            comment=row["comment"],
            removed=row["removed"],
            saved_at=row["saved_at"],
            saved_by=_name(
                row["saved_by__first_name"], row["saved_by__last_name"], row["saved_by__username"]
            ),
        )
        for row in DiagnosisRevision.objects.filter(
            case__in=readable_cases(user).filter(pk=case_id)
        )
        .order_by("case_sequence")
        .values(
            "diagnosis_id",
            "number",
            "parts",
            "text",
            "microscopic",
            "comment",
            "removed",
            "saved_at",
            "saved_by__first_name",
            "saved_by__last_name",
            "saved_by__username",
        )
    ]
