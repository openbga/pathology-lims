"""Second review before sign-out: the case's pathologist asks another pathologist of the
laboratory to review one or more parts, the reviewer replies, and the case's pathologist records
how the question was resolved or why the request was withdrawn (signout.models.SecondReview).

Who does what:

- The case's pathologist (its current assignment, holding the Pathologist role) asks, on an open
  case at a review stage (signout.selectors.review_stages), about parts a diagnosis draft in force
  covers, naming another active account that holds the Pathologist role itself. The same reviewer
  is not asked twice at once about a part: a request still waiting for that reviewer's reply on
  one of the parts refuses another.
- The reviewer named, still holding the Pathologist role, replies once, on an open case, and says
  whether they agree with the draft (ReviewAgreement). The answer is a record for the monthly
  figures (core.quality): it changes nothing about who may reply, close or sign.
- The case's pathologist, whoever that is now, closes each request once: Resolved, after its
  reply, or Withdrawn, at any time, with a note. A case is not signed out while one of its
  requests is open (reports.rules); asking changes neither the assignment nor who may sign.

The question and the reply are kept with the draft revisions they were about: the latest revision
of each draft in force covering a requested part when the question was asked and when the reply
was given (SecondReviewRevision). When those drafts change after the reply (a draft saved again,
removed, or another draft now covers a part), the reply is flagged as given on an earlier draft,
and the pathologist may ask again.

Each change holds the acting account (and, when asking, the reviewer named: accounts.acting),
locks the case (cases.services.lock_case_parts: every draft change and the sign-out take that lock
first), decides from readings taken under that lock and records the change with its audit event in
the same transaction, at READ COMMITTED. A page says which state it showed (`seen`): the case's
draft history as numbered (DiagnosisRevision.case_sequence) and, for closing, whether the request
had its reply. A change saved in between refuses the save.

Whose work an open request on a case in review is, for the worklist's panels and the dashboard's
figures (signout.dashboard), which count the same querysets: the reviewer's while they can reply
(asked_requests), otherwise the case's pathologist's, who closes it (requests_to_close). A request
is never in both. When it can only be closed and that pathologist cannot take cases, it is
nobody's, and the case is on the unassigned list (signout.selectors).

Who reads requests: those who read drafts (signout.permissions.DRAFT_READERS). The exchange never
reaches a report or the client portal.

Patient information. Nothing here reads a patient's details. The question, reply and closing note
are narrative, audited as written; their help says not to repeat a patient's name or identifiers.
"""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, F, Max, OuterRef, Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.acting import hold_actors, scope
from accounts.models import User
from cases.models import Part
from cases.selectors import readable_cases
from cases.services import CANCELLED, closed_stage, lock_case_parts
from cases.status import CANCELLED as CANCELLED_STAGE
from cases.status import with_status
from core.audit import record_event
from core.concurrency import at_read_committed
from cytology import gynecology
from jobs.locks import hold_group_names

from .models import (
    CLOSING_MAX,
    QUESTION_MAX,
    REPLY_MAX,
    Assignment,
    DiagnosisPart,
    DiagnosisRevision,
    ReviewAgreement,
    ReviewOutcome,
    ReviewStage,
    SecondReview,
    SecondReviewClosure,
    SecondReviewPart,
    SecondReviewReply,
    SecondReviewRevision,
    agreement_text,
)
from .permissions import GYNECOLOGY_UNAVAILABLE, is_pathologist, own_roles
from .selectors import pathologist_label, pathologists, require_draft_reader, review_stages

ISOLATION = "Second reviews are changed only at READ COMMITTED isolation."
NOT_A_RECORD = "Choose a record from the list."
NOT_TEXT = "Give this as text."
NO_CASE = "Choose a case you may open."
NOT_ALLOWED = "Only an account that holds the Pathologist role takes part in a second review."
NOT_OPEN = "This case is past review: second reviews are no longer asked or answered here."
NOT_ASSIGNED = "This case has no pathologist. Take it, or ask for it to be assigned to you, first."
NOT_YOURS = (
    "This case is assigned to {person}: only the case's pathologist asks for a second review or "
    "closes one."
)
NO_REVIEWER = "Choose another active account that holds the Pathologist role."
YOURSELF = "Choose another pathologist: you cannot review your own case."
NO_PARTS = "Choose at least one part."
NOT_COVERED = "Part {part} has no diagnosis draft to review. Draft its diagnosis first."
PART_NOT_IN_CASE = "Choose parts of this case."
ALREADY_ASKED = (
    "{person} has not replied yet to an earlier request about part {part}. Wait for the reply or "
    "withdraw that request first."
)
QUESTION_REQUIRED = "Give the question for the reviewer."
REPLY_REQUIRED = "Give your reply."
AGREEMENT_REQUIRED = "Choose whether you agree with the draft, or Opinion only."
NOTE_REQUIRED = "Say how the question was resolved, or why you withdraw the request."
TOO_LONG = "Keep this to {limit} characters."
NO_REVIEW = "This second review is not a request of this case."
NOT_REVIEWER = "This second review was asked of {person}: only they reply."
REPLIED = "This second review has its reply already."
OWN_CASE = (
    "This case is now assigned to you: you cannot review your own case. Its pathologist can "
    "withdraw the request."
)
OWN_REPLY = "You replied to this request yourself: withdraw it, or ask another pathologist."
CLOSED = "This second review is closed already: it was {outcome} by {person} at {time}."
NO_REPLY = "Wait for the reply before resolving, or withdraw the request."
OUTCOME_REQUIRED = "Choose Resolved or Withdrawn."
DRAFTS_MOVED = (
    "The case's diagnosis drafts changed after this page was drawn. Nothing was saved; read the "
    "current drafts and try again."
)
REVIEW_MOVED = (
    "This second review changed after this page was drawn. Nothing was saved; read it again and "
    "try again."
)
UNREAD = "Reload the page and try again."


def _read_committed():
    if not at_read_committed():
        raise ValidationError(ISOLATION)


def _pk(value, name):
    if hasattr(value, "_meta"):
        value = value.pk
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({name: NOT_A_RECORD})
    return value


def _part_ids(parts):
    if isinstance(parts, (str, bytes)) or parts is None:
        raise ValidationError({"parts": NOT_A_RECORD})
    try:
        ids = [_pk(item, "parts") for item in parts]
    except TypeError:
        raise ValidationError({"parts": NOT_A_RECORD}) from None
    if not ids:
        raise ValidationError({"parts": NO_PARTS})
    if len(set(ids)) != len(ids):
        raise ValidationError({"parts": NOT_A_RECORD})
    return ids


def _text(name, value, limit, required):
    if not isinstance(value, str) or "\x00" in value:
        raise ValidationError({name: NOT_TEXT})
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not value:
        raise ValidationError({name: required})
    if len(value) > limit:
        raise ValidationError({name: TOO_LONG.format(limit=limit)})
    return value


def _when(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%d %H:%M")


# --- Readings ------------------------------------------------------------------------------------


def draft_mark(case_id):
    """The case's draft history as numbered now: its latest revision's case_sequence (0: none).
    Every draft change takes the case lock and the next number, so an unchanged mark under that
    lock means unchanged drafts."""
    return (
        DiagnosisRevision.objects.filter(case_id=case_id).aggregate(mark=Max("case_sequence"))[
            "mark"
        ]
        or 0
    )


def _latest(case_ids):
    """{draft id: its latest revision id} for the drafts in force of cases `case_ids`."""
    return dict(
        DiagnosisRevision.objects.filter(
            diagnosis__case_id__in=case_ids,
            diagnosis__removed_at__isnull=True,
            number=F("diagnosis__revision"),
        ).values_list("diagnosis_id", "pk")
    )


def _in_force(case_ids, latest=None):
    """For cases `case_ids`: {part id: latest revision id of the draft in force that covers it},
    for parts that are not rejected."""
    latest = _latest(case_ids) if latest is None else latest
    return {
        part: latest[draft]
        for part, draft in DiagnosisPart.objects.filter(
            diagnosis__case_id__in=case_ids,
            diagnosis__removed_at__isnull=True,
            released_at__isnull=True,
            part__rejection__isnull=True,
        ).values_list("part_id", "diagnosis_id")
        if draft in latest
    }


def _covering(in_force, part_ids):
    return {in_force[pk] for pk in part_ids if pk in in_force}


def covering_revisions(case_id, part_ids):
    """The ids of the latest revision of each draft in force of case `case_id` that covers one of
    `part_ids` (rejected parts left out): what a question or a reply is about."""
    return _covering(_in_force([case_id]), part_ids)


def open_count(case_id):
    """How many of case `case_id`'s requests are not closed: the sign-out waits for them."""
    return SecondReview.objects.filter(case_id=case_id, closure__isnull=True).count()


@dataclass(frozen=True)
class ReviewRow:
    """A request as those who read drafts see it."""

    pk: int
    case_pk: int
    sequence: int
    parts: str  # "A, B"
    part_pks: tuple
    requested_by: str
    requested_by_pk: int
    requested_at: object
    reviewer: str
    reviewer_pk: int
    question: str
    asked: str  # "Diagnosis 3, revision 2; ..."
    reply: str
    agreement: str  # as shown: a ReviewAgreement label or Not recorded; "" without a reply
    replied_by: str
    replied_by_pk: int | None
    replied_at: object
    replied: str
    replied_ids: frozenset
    outcome: str
    outcome_label: str
    note: str
    closed_by: str
    closed_at: object
    changed_since_reply: bool

    @property
    def parts_phrase(self):
        """ "part A" or "parts A, B"."""
        return f"part{'s' if len(self.part_pks) != 1 else ''} {self.parts}"

    @property
    def title(self):
        return f"Request {self.sequence}: {self.parts_phrase}"

    @property
    def is_open(self):
        return not self.outcome

    @property
    def has_reply(self):
        return self.replied_at is not None

    @property
    def state(self):
        """What the request's close page claims it showed."""
        return "replied" if self.has_reply else "asked"


def _revisions_text(rows):
    return "; ".join(f"draft of {parts}, revision {number}" for parts, number in rows)


def _rows(queryset, *, flags=True):
    reviews = list(
        queryset.select_related("requested_by", "reviewer", "reply__replied_by")
        .select_related("closure__closed_by")
        .order_by("case_id", "sequence")
    )
    ids = [review.pk for review in reviews]
    parts = {}
    for review_id, part_id, letter in (
        SecondReviewPart.objects.filter(review_id__in=ids)
        .order_by("part__sequence")
        .values_list("review_id", "part_id", "part__designator")
    ):
        parts.setdefault(review_id, []).append((part_id, letter))
    kept = {}
    for review_id, stage, revision_id, letters, number in (
        SecondReviewRevision.objects.filter(review_id__in=ids)
        .order_by("revision__case_sequence")
        .values_list("review_id", "stage", "revision_id", "revision__parts", "revision__number")
    ):
        kept.setdefault((review_id, stage), []).append((revision_id, letters, number))
    cases = {review.case_id for review in reviews}
    latest_of = _latest(cases) if flags and reviews else {}
    latest = set(latest_of.values())
    in_force = _in_force(cases, latest_of) if flags and reviews else {}
    rows = []
    for review in reviews:
        named = parts.get(review.pk, [])
        part_pks = tuple(pk for pk, _ in named)
        reply = getattr(review, "reply", None)
        closure = getattr(review, "closure", None)
        replied = kept.get((review.pk, ReviewStage.REPLIED), [])
        replied_ids = frozenset(pk for pk, _, _ in replied)
        # Earlier draft: a revision replied on is no longer its draft's latest in force (saved
        # again, removed, or a part moved away), or a draft the reply did not see now covers a
        # part. Rejected parts are left out of `in_force`; a covered part can only be rejected
        # once its draft is saved again or removed, which flags the reply already.
        changed = bool(
            flags
            and reply is not None
            and (replied_ids - latest or _covering(in_force, part_pks) - replied_ids)
        )
        rows.append(
            ReviewRow(
                pk=review.pk,
                case_pk=review.case_id,
                sequence=review.sequence,
                parts=", ".join(letter for _, letter in named),
                part_pks=part_pks,
                requested_by=pathologist_label(review.requested_by),
                requested_by_pk=review.requested_by_id,
                requested_at=review.requested_at,
                reviewer=pathologist_label(review.reviewer),
                reviewer_pk=review.reviewer_id,
                question=review.question,
                asked=_revisions_text(
                    (letters, number)
                    for _, letters, number in kept.get((review.pk, ReviewStage.ASKED), [])
                ),
                reply=reply.text if reply else "",
                agreement=agreement_text(reply.agreement) if reply else "",
                replied_by=pathologist_label(reply.replied_by) if reply else "",
                replied_by_pk=reply.replied_by_id if reply else None,
                replied_at=reply.replied_at if reply else None,
                replied=_revisions_text((letters, number) for _, letters, number in replied),
                replied_ids=replied_ids,
                outcome=closure.outcome if closure else "",
                outcome_label=closure.get_outcome_display() if closure else "",
                note=closure.note if closure else "",
                closed_by=pathologist_label(closure.closed_by) if closure else "",
                closed_at=closure.closed_at if closure else None,
                changed_since_reply=changed,
            )
        )
    return rows


def case_reviews(user, case_id):
    """The requests of case `case_id` (one the reader may open), oldest first. For draft readers
    only (signout.selectors.require_draft_reader)."""
    require_draft_reader(user)
    return _rows(SecondReview.objects.filter(case__in=readable_cases(user).filter(pk=case_id)))


def review_of(user, case_id, review_id):
    """One request of case `case_id`, or None. For draft readers only."""
    require_draft_reader(user)
    rows = _rows(
        SecondReview.objects.filter(case__in=readable_cases(user).filter(pk=case_id), pk=review_id)
    )
    return rows[0] if rows else None


@dataclass(frozen=True)
class AskedRow:
    """A request waiting for the reader's reply, as their worklist lists it."""

    pk: int
    case_pk: int
    case_number: str
    case_is_demonstration: bool
    parts: str
    requested_by: str
    requested_at: object

    @property
    def parts_phrase(self):
        return f"part{'s' if ', ' in self.parts else ''} {self.parts}"


def _open_requests(user):
    """The requests not closed, on the cases `user` may read that are at a review stage."""
    cases = with_status(readable_cases(user)).filter(status__in=review_stages())
    return SecondReview.objects.filter(closure__isnull=True, case__in=cases.values("pk"))


def _on_a_case_of(user):
    """On a request: its case is assigned to `user` now."""
    return Exists(
        Assignment.objects.filter(
            case_id=OuterRef("case_id"), replaced_by__isnull=True, pathologist_id=user.pk
        )
    )


def asked_requests(user):
    """The requests waiting for `user`'s reply, as a queryset. None for an account that does not
    hold the Pathologist role itself (others are never asked), and none on a case the reviewer has
    since taken over: nobody reviews their own case."""
    if not is_pathologist(own_roles(user)):
        return SecondReview.objects.none()
    waiting = _open_requests(user).filter(reviewer_id=user.pk, reply__isnull=True)
    return waiting.exclude(_on_a_case_of(user))


def requests_to_close(user):
    """The requests `user` has to close, as a queryset: on the cases assigned to them, those that
    have their reply and those that can no longer get one, because the reviewer cannot take cases
    now or is `user`. `since` is when the request began to wait for this: at its reply, or at the
    request when no reply can come. None for an account that does not hold the Pathologist role
    itself."""
    since = Coalesce("reply__replied_at", "requested_at")
    if not is_pathologist(own_roles(user)):
        return SecondReview.objects.annotate(since=since).none()
    able = pathologists().filter(pk=OuterRef("reviewer_id"))
    return (
        _open_requests(user)
        .annotate(since=since)
        .filter(
            _on_a_case_of(user), Q(reply__isnull=False) | Q(reviewer_id=user.pk) | ~Exists(able)
        )
    )


def part_letters(review_ids):
    """{request id: its part letters, "A, B"}."""
    letters = {}
    for review_id, letter in (
        SecondReviewPart.objects.filter(review_id__in=review_ids)
        .order_by("part__sequence")
        .values_list("review_id", "part__designator")
    ):
        letters.setdefault(review_id, []).append(letter)
    return {review_id: ", ".join(named) for review_id, named in letters.items()}


def asked_of(user):
    """The rows of asked_requests(user), oldest first."""
    reviews = list(
        asked_requests(user).select_related("case", "requested_by").order_by("requested_at", "pk")
    )
    letters = part_letters([review.pk for review in reviews])
    return [
        AskedRow(
            pk=review.pk,
            case_pk=review.case_id,
            case_number=review.case.number,
            case_is_demonstration=review.case.is_demonstration,
            parts=letters.get(review.pk, ""),
            requested_by=pathologist_label(review.requested_by),
            requested_at=review.requested_at,
        )
        for review in reviews
    ]


# Why no reply can come to a request without one.
NOW_YOURS = "yours"  # the reviewer is the case's pathologist now
INACTIVE = "inactive"  # the reviewer's account is inactive
NOT_PATHOLOGIST = "not_pathologist"  # the reviewer no longer holds the Pathologist role


@dataclass(frozen=True)
class ClosingRow:
    """A request the reader has to close, as their worklist lists it: never what was asked or
    answered."""

    pk: int
    case_pk: int
    case_number: str
    case_is_demonstration: bool
    parts_phrase: str
    reviewer: str
    requested_at: object
    replied_at: object  # None when no reply can come
    earlier_draft: bool  # the drafts changed after the reply
    own_reply: bool  # the reader gave the reply, so they can only withdraw the request
    no_reply: str  # NOW_YOURS, INACTIVE or NOT_PATHOLOGIST; "" with a reply


def closing_rows(user):
    """The rows of requests_to_close(user): those with a reply first, then those that can get
    none, each oldest first."""
    found = list(
        requests_to_close(user)
        .order_by(F("reply__replied_at").asc(nulls_last=True), "requested_at", "pk")
        .values_list("pk", "case__number", "case__is_demonstration", "reviewer__is_active")
    )
    # Through _rows, so that a reply on an earlier draft is judged as the case's page judges it.
    rows = {row.pk: row for row in _rows(SecondReview.objects.filter(pk__in=[f[0] for f in found]))}
    closing = []
    for pk, number, is_demonstration, reviewer_active in found:
        row = rows[pk]
        if row.has_reply:
            no_reply = ""
        elif row.reviewer_pk == user.pk:
            no_reply = NOW_YOURS
        else:
            no_reply = NOT_PATHOLOGIST if reviewer_active else INACTIVE
        closing.append(
            ClosingRow(
                pk=pk,
                case_pk=row.case_pk,
                case_number=number,
                case_is_demonstration=is_demonstration,
                parts_phrase=row.parts_phrase,
                reviewer=row.reviewer,
                requested_at=row.requested_at,
                replied_at=row.replied_at,
                earlier_draft=row.changed_since_reply,
                own_reply=row.replied_by_pk == user.pk,
                no_reply=no_reply,
            )
        )
    return closing


def reviewers(user):
    """The accounts the case's pathologist may ask now: active staff accounts that hold the
    Pathologist role themselves, other than `user`, by name."""
    return pathologists().exclude(pk=user.pk).order_by("first_name", "last_name", "username", "pk")


# --- Changes -------------------------------------------------------------------------------------


def _hold(actor, others=()):
    _read_committed()
    if getattr(actor, "pk", None) is None:
        raise PermissionDenied(NOT_ALLOWED)
    named = [actor, *(User(pk=pk) for pk in others if pk != actor.pk)]
    readings = {reading.pk: reading for reading in hold_actors(named)}
    current = readings.get(actor.pk)
    if current is None:
        raise PermissionDenied(NOT_ALLOWED)
    return current, readings


def _lock(current, case_id, part_ids=None):
    """Under the case lock: the case (open, at a review stage, not gynecologic), the actor holding
    the Pathologist role, and the case's current assignment."""
    try:
        case, _parts = lock_case_parts(actor=current, case_id=case_id, part_ids=part_ids or [])
    except ValidationError as exc:
        errors = getattr(exc, "error_dict", None) or {}
        if "parts" in errors:
            raise ValidationError({"parts": PART_NOT_IN_CASE}) from exc
        stage = closed_stage(exc)
        if stage == CANCELLED_STAGE:
            raise ValidationError(CANCELLED, code="cancelled") from exc
        if stage is not None:
            raise ValidationError(NOT_OPEN, code="not_open") from exc
        raise ValidationError(NO_CASE) from exc
    if gynecology.is_gynecologic(case.pk):
        raise ValidationError(GYNECOLOGY_UNAVAILABLE, code="workflow")
    if not is_pathologist(hold_group_names(current.pk, mode="key share")):
        raise PermissionDenied(NOT_ALLOWED)
    if case.status not in review_stages():
        raise ValidationError(NOT_OPEN, code="not_open")
    assignment = (
        Assignment.objects.filter(case_id=case.pk, replaced_by__isnull=True)
        .select_related("pathologist")
        .first()
    )
    return case, assignment


def _require_case_pathologist(current, assignment):
    if assignment is None:
        raise ValidationError(NOT_ASSIGNED, code="not_assigned")
    if assignment.pathologist_id != current.pk:
        raise ValidationError(
            NOT_YOURS.format(person=pathologist_label(assignment.pathologist)), code="not_yours"
        )


def _check_mark(case_id, seen):
    if type(seen) is not int or seen != draft_mark(case_id):
        raise ValidationError(DRAFTS_MOVED, code="moved")


def _locked_review(case_id, review_id):
    review = (
        SecondReview.objects.select_for_update(of=("self",))
        .select_related("reviewer")
        .filter(case_id=case_id, pk=review_id)
        .first()
    )
    if review is None:
        raise ValidationError(NO_REVIEW)
    closure = SecondReviewClosure.objects.filter(review=review).select_related("closed_by").first()
    reply = SecondReviewReply.objects.filter(review=review).first()
    return review, reply, closure


def _closed(closure):
    return ValidationError(
        CLOSED.format(
            outcome=closure.get_outcome_display().lower(),
            person=pathologist_label(closure.closed_by),
            time=_when(closure.closed_at),
        ),
        code="closed",
    )


def _keep_revisions(review, stage, revisions):
    SecondReviewRevision.objects.bulk_create(
        SecondReviewRevision(review=review, stage=stage, revision_id=pk) for pk in sorted(revisions)
    )


def _audited(review, letters, revisions):
    return {
        "case": review.case_id,
        "sequence": review.sequence,
        "parts": letters,
        "reviewer": review.reviewer_id,
        "question": review.question,
        "revisions": sorted(revisions),
    }


@transaction.atomic
def ask_review(*, actor, case_id, reviewer, parts, question, seen):
    """Ask `reviewer` (an account or its id) to review `parts` (ids of the case's parts) of case
    `case_id` with `question`, as the case's pathologist, from a page that showed draft history
    `seen` (draft_mark). Returns the SecondReview."""
    case_id = _pk(case_id, "case")
    reviewer_id = _pk(reviewer, "reviewer")
    part_ids = _part_ids(parts)
    question = _text("question", question, QUESTION_MAX, QUESTION_REQUIRED)
    current, readings = _hold(actor, [reviewer_id])
    with scope(list(readings.values())):
        case, assignment = _lock(current, case_id, part_ids)
        _require_case_pathologist(current, assignment)
        if reviewer_id == current.pk:
            raise ValidationError({"reviewer": YOURSELF})
        named = readings.get(reviewer_id)
        if (
            named is None
            or named.client_id is not None
            or not named.is_active
            or not is_pathologist(hold_group_names(named.pk, mode="key share"))
        ):
            raise ValidationError({"reviewer": NO_REVIEWER})
        _check_mark(case.pk, seen)
        letters = dict(
            Part.objects.filter(case_id=case.pk, pk__in=part_ids, rejection__isnull=True)
            .order_by("sequence")
            .values_list("pk", "designator")
        )
        if len(letters) != len(part_ids):
            raise ValidationError({"parts": PART_NOT_IN_CASE})
        covered = set(
            DiagnosisPart.objects.filter(
                part_id__in=part_ids, released_at__isnull=True, diagnosis__removed_at__isnull=True
            ).values_list("part_id", flat=True)
        )
        for pk, letter in letters.items():
            if pk not in covered:
                raise ValidationError({"parts": NOT_COVERED.format(part=letter)})
        reviews = SecondReview.objects.select_for_update(of=("self",)).filter(case_id=case.pk)
        existing = list(reviews.order_by("sequence").values_list("pk", "sequence"))
        waiting = (
            SecondReviewPart.objects.filter(
                review__case_id=case.pk,
                review__reviewer_id=reviewer_id,
                review__reply__isnull=True,
                review__closure__isnull=True,
                part_id__in=part_ids,
            )
            .order_by("part__sequence")
            .values_list("part__designator", flat=True)
            .first()
        )
        if waiting is not None:
            raise ValidationError(
                {"reviewer": ALREADY_ASKED.format(person=pathologist_label(named), part=waiting)}
            )
        review = SecondReview.objects.create(
            case_id=case.pk,
            sequence=(existing[-1][1] + 1) if existing else 1,
            requested_by=current,
            requested_at=timezone.now(),
            reviewer_id=reviewer_id,
            question=question,
        )
        SecondReviewPart.objects.bulk_create(
            SecondReviewPart(review=review, part_id=pk) for pk in letters
        )
        revisions = covering_revisions(case.pk, part_ids)
        _keep_revisions(review, ReviewStage.ASKED, revisions)
        record_event(
            actor=current,
            action="second_review.asked",
            obj=review,
            after=_audited(review, ", ".join(letters.values()), revisions),
        )
        return review


@transaction.atomic
def reply_review(*, actor, case_id, review_id, agreement, text, seen):
    """Reply to request `review_id` of case `case_id`, as its reviewer, with `agreement` (a
    ReviewAgreement value) and `text`, from a page that showed draft history `seen` (draft_mark).
    Returns the SecondReviewReply."""
    case_id = _pk(case_id, "case")
    review_id = _pk(review_id, "review")
    if agreement not in ReviewAgreement.values:
        raise ValidationError({"agreement": AGREEMENT_REQUIRED})
    text = _text("text", text, REPLY_MAX, REPLY_REQUIRED)
    current, readings = _hold(actor)
    with scope(list(readings.values())):
        case, assignment = _lock(current, case_id)
        review, reply, closure = _locked_review(case.pk, review_id)
        if review.reviewer_id != current.pk:
            raise PermissionDenied(NOT_REVIEWER.format(person=pathologist_label(review.reviewer)))
        if closure is not None:
            raise _closed(closure)
        if reply is not None:
            raise ValidationError(REPLIED, code="replied")
        if assignment is not None and assignment.pathologist_id == current.pk:
            # The reviewer took the case over since: nobody reviews their own case.
            raise ValidationError(OWN_CASE, code="own_case")
        _check_mark(case.pk, seen)
        part_ids = list(SecondReviewPart.objects.filter(review=review).values_list("part_id"))
        revisions = covering_revisions(case.pk, [pk for (pk,) in part_ids])
        made = SecondReviewReply.objects.create(
            review=review,
            replied_by=current,
            replied_at=max(timezone.now(), review.requested_at),
            text=text,
            agreement=agreement,
        )
        _keep_revisions(review, ReviewStage.REPLIED, revisions)
        record_event(
            actor=current,
            action="second_review.replied",
            obj=review,
            after={
                "case": review.case_id,
                "sequence": review.sequence,
                "reply": text,
                "agreement": agreement,
                "revisions": sorted(revisions),
            },
        )
        return made


@transaction.atomic
def close_review(*, actor, case_id, review_id, outcome, note, seen):
    """Close request `review_id` of case `case_id` as the case's pathologist: `outcome` Resolved
    (after its reply) or Withdrawn, with `note`, from a page that showed `seen`: the request's
    state ("asked" or "replied") and the draft history (draft_mark), as "replied.12". Returns the
    SecondReviewClosure."""
    case_id = _pk(case_id, "case")
    review_id = _pk(review_id, "review")
    if outcome not in ReviewOutcome.values:
        raise ValidationError({"outcome": OUTCOME_REQUIRED})
    note = _text("note", note, CLOSING_MAX, NOTE_REQUIRED)
    state, _, mark = seen.partition(".") if isinstance(seen, str) else ("", "", "")
    current, readings = _hold(actor)
    with scope(list(readings.values())):
        case, assignment = _lock(current, case_id)
        _require_case_pathologist(current, assignment)
        review, reply, closure = _locked_review(case.pk, review_id)
        if closure is not None:
            raise _closed(closure)
        if state != ("replied" if reply else "asked"):
            raise ValidationError(REVIEW_MOVED, code="moved")
        if not (mark.isascii() and mark.isdigit() and len(mark) <= 19):
            raise ValidationError(UNREAD, code="moved")
        _check_mark(case.pk, int(mark))
        if outcome == ReviewOutcome.RESOLVED and reply is None:
            raise ValidationError({"outcome": NO_REPLY})
        if outcome == ReviewOutcome.RESOLVED and reply.replied_by_id == current.pk:
            raise ValidationError({"outcome": OWN_REPLY})
        made = SecondReviewClosure.objects.create(
            review=review,
            outcome=outcome,
            note=note,
            closed_by=current,
            closed_at=max(timezone.now(), reply.replied_at if reply else review.requested_at),
        )
        record_event(
            actor=current,
            action=f"second_review.{outcome}",
            obj=review,
            after={
                "case": review.case_id,
                "sequence": review.sequence,
                "outcome": outcome,
                "note": note,
            },
        )
        return made
