"""Emergency access changes: starting a use, ending it early, reviewing it, and the laboratory's
settings (docs/safeguards.md, "Emergency access"). What a use gives is decided in emergency.access.

Each change holds the acting account (accounts.acting.hold_actor) before anything else, decides
from the account as held and from rows read under the locks below, records an attributed change
event in the same transaction, and refuses to run at an isolation stricter than READ COMMITTED,
where a read under a lock would come from a snapshot older than the lock.

Lock order, after the acting account (which comes first everywhere):

1. the person's start lock (START_LOCK, advisory, for a start: two starts of one person take
   turns);
2. the settings lock (SETTINGS_LOCK, advisory): a save takes it exclusively, a start shared, so a
   save waits for the starts under way and a start that begins during a save reads the saved
   settings; then the settings row;
3. the case, FOR SHARE (a start decides it exists; cases.services' order puts the case after the
   accounts and reference rows, which a start does not take);
4. the use row: FOR SHARE for a reveal (emergency.access.locked_grant), FOR UPDATE to end or
   review it.

A reveal takes the reveal confirmation rule's lock (core.reveal_confirmation) after the use; no
change here takes that lock, so the two orders never cross.

Who reviews. The Administrator role, never the person who used it (REVIEW_ROLES), checked here on
the account as held and by the database (migration 0002). Access review, a later item, adds the
holders of its own capability.

Basis: 45 CFR §164.312(a)(2)(ii), emergency access procedure (Required; United States): the
laboratory establishes the procedure; this supplies a means, with its reason, time limit, record
and review. Nothing here makes a laboratory meet any rule.
"""

import hashlib
from datetime import timedelta

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import F

from accounts.acting import hold_actor
from accounts.roles import ROLE_LABELS, ROLES
from core.audit import record_event
from core.concurrency import at_read_committed
from core.request_logging import current_request_id
from core.signoffs import name_of, roles_label

from . import access
from .models import (
    MAX_MINUTES,
    MAX_REASONS,
    MIN_MINUTES,
    REASON_MAX,
    EmergencyOutcome,
    EmergencyReview,
    EmergencySettings,
    EmergencyUse,
    EmergencyUseEnd,
    EndCause,
)

# Advisory locks (PostgreSQL's two-key form): one person's starts (second key: the account), and
# the settings (second key 0).
START_LOCK = 19590
SETTINGS_LOCK = (19591, 0)
INT4 = 2**31 - 1

REVIEW_ROLES = ("admin",)
SETTINGS_ROLES = ("admin",)
EXPLANATION_LIMIT = 1000
NOTE_LIMIT = 2000
REASON_LIMIT = 2000

STARTED = "emergency_access.started"
ENDED = "emergency_access.ended"
REVIEWED = "emergency_access.reviewed"
SETTINGS_CHANGED = "emergency_access.settings_changed"

NOT_ELIGIBLE = "Your account cannot use emergency access."
NOT_SET_UP = (
    "Emergency access cannot be started: the laboratory has not set a time limit for it. An "
    "administrator sets it on Security settings."
)
ALREADY_HOLDS = (
    "You can see patient information without emergency access, so none was started. Reveal it "
    "on the case's page."
)
SETTINGS_CHANGED_SINCE = (
    "The laboratory changed its emergency access settings after this page was opened. What you "
    "typed is kept; read the time limit again and start again if you still need it."
)
REASON_REQUIRED = "Choose why you need it."
EXPLANATION_REQUIRED = "Say why you need it, without patient information."
ALREADY_ENDED = "This use of emergency access has already ended."
NOT_YOURS = "Only the person who started emergency access can end it."
OWN_USE = "Someone other than the person who used emergency access reviews it."
STILL_IN_FORCE = "This use is still in force. Review it once it has ended."
ALREADY_REVIEWED = (
    "Someone recorded a review of this use after this page was opened. Their review is shown below."
)
NOT_A_REVIEWER = "Only the Administrator role reviews emergency access."
EVIDENCE_CHANGED = (
    "This form no longer matches what this use shows you: a read was recorded, the use ended or "
    "gives again, or the page was opened more than 8 hours ago. Nothing was recorded. Check the "
    "reads listed now and record your review again; your note is kept."
)
NOTE_REQUIRED = "Say what you checked and found, without patient information."
OUTCOME_REQUIRED = "Choose the outcome."
MINUTES_RANGE = f"Choose from {MIN_MINUTES} to {MAX_MINUTES} minutes, or leave it empty."
ROLES_REQUIRED = "Choose at least one role to tell, or leave the time limit empty."
SETTINGS_STALE = (
    "The emergency access settings were changed after you opened this form. Your input has been "
    "kept; reload and compare the current settings before saving again."
)
NOTHING_CHANGED = "Nothing changed: the settings already read this way."


class AlreadyInForce(Exception):
    """The person already has a use in force on the case: `use`."""

    def __init__(self, use):
        super().__init__("Emergency access is already in force on this case.")
        self.use = use


def _read_committed():
    if not at_read_committed():
        raise RuntimeError("Emergency access changes run at READ COMMITTED.")


def _whole(value, field, *, minimum=0):
    """`value` as a real integer of at least `minimum`, or a ValidationError on `field`."""
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValidationError({field: "This value is not one this form offers."})
    return value


def _text(value, field, *, limit, required):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError({field: "This value is not one this form offers."})
    value = value.strip()
    if not value:
        raise ValidationError({field: required})
    if len(value) > limit:
        raise ValidationError({field: f"Keep it to {limit} characters or fewer."})
    return value


def clean_reason(reason, offered):
    """`reason` when it is one of the laboratory's reasons `offered` (as the settings read under
    their lock), else a ValidationError."""
    if not isinstance(reason, str) or reason not in offered:
        raise ValidationError({"reason": REASON_REQUIRED})
    return reason


def clean_explanation(explanation):
    return _text(explanation, "explanation", limit=EXPLANATION_LIMIT, required=EXPLANATION_REQUIRED)


def _held(actor):
    """The acting account, held until the transaction ends (accounts.acting.hold_actor) and read
    under its lock: taken first, before every other lock of the change."""
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied(NOT_ELIGIBLE)
    return current


def _settings_for_update(*, shared):
    """The settings row read under the settings lock (exclusive for a save, shared for a start),
    or None when never saved."""
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {function}(%s, %s)", list(SETTINGS_LOCK))
    rows = EmergencySettings.objects.filter(pk=1)
    return (rows if shared else rows.select_for_update()).first()


def revision_of(row):
    """The settings' revision a form shows and claims: 0 for settings never saved."""
    return row.revision if row is not None else 0


# Starting ------------------------------------------------------------------------------------


@transaction.atomic
def start(*, actor, case_id, reason, explanation, settings_revision):
    """Start a use of emergency access on case `case_id` for `actor`, for the laboratory's time
    limit from now by the database's clock. `settings_revision` is the settings' revision the page
    showed (its time limit and who is told): settings saved since refuse the start.

    Raises PermissionDenied when the account may not use emergency access, ValidationError when
    the laboratory has not set it up, the settings changed, the account needs none (it holds "Can
    view patient information") or the reason or explanation is refused, AlreadyInForce, and
    Case.DoesNotExist when the case is not one the account may open. Returns the use."""
    from cases.models import Case
    from cases.selectors import readable_cases
    from jobs.locks import share_lock

    _read_committed()
    explanation = clean_explanation(explanation)
    if isinstance(case_id, bool) or not isinstance(case_id, int):
        raise Case.DoesNotExist("No such case.")
    settings_revision = _whole(settings_revision, "__all__")
    if getattr(actor, "pk", None) is None:
        raise PermissionDenied(NOT_ELIGIBLE)
    current = _held(actor)
    with connection.cursor() as cursor:  # after the hold: two starts of one person take turns
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [START_LOCK, current.pk % INT4])
    if not access.is_eligible(current):
        raise PermissionDenied(NOT_ELIGIBLE)
    row = _settings_for_update(shared=True)
    if revision_of(row) != settings_revision:
        raise ValidationError(SETTINGS_CHANGED_SINCE)
    if not access.is_set_up(row):
        raise ValidationError(NOT_SET_UP)
    reason = clean_reason(reason, row.reasons)
    from core.patient_information import may_view

    if may_view(current):
        raise ValidationError(ALREADY_HOLDS)
    if not share_lock(Case, [case_id]) or not readable_cases(current).filter(pk=case_id).exists():
        raise Case.DoesNotExist("No such case.")
    # The clock read after the locks names the start (emergency.access.decision_time), and the
    # previous use is checked against it: one that ran out meanwhile no longer stops this one.
    now = access.decision_time()
    existing = (
        EmergencyUse.objects.filter(access.not_over(now), user_id=current.pk, case_id=case_id)
        .order_by("-ends_at", "-pk")
        .first()
    )
    if existing is not None:
        raise AlreadyInForce(existing)
    case = Case.objects.only("number", "is_demonstration").get(pk=case_id)
    use = EmergencyUse.objects.create(
        user=current,
        user_name=name_of(current),
        user_username=current.get_username(),
        user_roles=roles_label(current),
        case_id=case_id,
        reason=reason,
        explanation=explanation,
        minutes=row.minutes,
        started_at=now,
        ends_at=now + timedelta(minutes=row.minutes),
        request_ref=current_request_id(),
    )
    record_event(
        actor=current,
        action=STARTED,
        obj=use,
        after={
            "case": case_id,
            "case_number": case.number,
            "reason": reason,
            "minutes": use.minutes,
            "started_at": use.started_at.isoformat(),
            "ends_at": use.ends_at.isoformat(),
        },
        # The person's own words, audited as written (its help says to leave out patient
        # information).
        reason=explanation,
    )
    from .notices import record_notices

    record_notices(use, case.number, row)
    return use


# Ending early --------------------------------------------------------------------------------


@transaction.atomic
def end(*, actor, use_id):
    """End `actor`'s own use `use_id` now. The use is locked FOR UPDATE, so the reveals under way
    finish first, their access records included, and every later one reads the end. The end is
    dated by the clock read after that lock (emergency.access.decision_time), the clock its expiry
    is checked against too. Raises EmergencyUse.DoesNotExist, PermissionDenied for another person's
    use, ValidationError when it has already ended (by its time limit, or ended early)."""
    _read_committed()
    if isinstance(use_id, bool) or not isinstance(use_id, int):
        raise EmergencyUse.DoesNotExist("No such use of emergency access.")
    current = _held(actor)
    if not current.is_active or current.client_id is not None:
        raise PermissionDenied(NOT_YOURS)
    use = EmergencyUse.objects.select_for_update(of=("self",)).filter(pk=use_id).first()
    if use is None:
        raise EmergencyUse.DoesNotExist("No such use of emergency access.")
    if use.user_id != current.pk:
        raise PermissionDenied(NOT_YOURS)
    # Read again under the lock, at one clock: an end or the time limit reached while this waited.
    at = access.decision_time()
    if not EmergencyUse.objects.filter(access.not_over(at), pk=use.pk).exists():
        raise ValidationError(ALREADY_ENDED)
    ending = EmergencyUseEnd.objects.create(
        use=use, ended_at=at, cause=EndCause.PERSON, request_ref=current_request_id()
    )
    record_event(
        actor=current,
        action=ENDED,
        obj=use,
        after={"ended_at": ending.ended_at.isoformat(), "case": use.case_id},
    )
    return ending


# Ending with the case --------------------------------------------------------------------------


def end_for_case(*, actor, case_id):
    """Lock every use of emergency access not over on case `case_id`, in the transaction of the move
    to another patient or the cancellation that calls it (cases.corrections.when_case_left, after
    the patients' and the case's locks): the use was started for that case's patient and work,
    which it no longer is. Each use is locked FOR UPDATE, so a reveal under way finishes first, its
    access record included. Returns the function that ends those in force at `at` (the move's or
    the cancellation's one time, which cases.corrections reads after these locks: an end is never
    dated before the change that caused it), cause CASE, by the account that moved or cancelled
    the case, and returns the ends recorded; or None when no use is open on the case."""
    _read_committed()
    candidates = list(
        EmergencyUse.objects.filter(access.not_over(), case_id=case_id).values_list("pk", flat=True)
    )
    if not candidates:
        return None
    locked = list(
        EmergencyUse.objects.select_for_update(of=("self",))
        .filter(pk__in=candidates)
        .order_by("pk")
        .values_list("pk", flat=True)
    )

    def finish(at):
        ends = []
        for use in EmergencyUse.objects.filter(access.in_force(at), pk__in=locked).order_by("pk"):
            ends.append(
                EmergencyUseEnd.objects.create(
                    use=use, ended_at=at, cause=EndCause.CASE, request_ref=current_request_id()
                )
            )
            record_event(
                actor=actor,
                action=ENDED,
                obj=use,
                after={"ended_at": at.isoformat(), "case": case_id, "cause": EndCause.CASE},
            )
        return ends

    return finish


# Reviewing -----------------------------------------------------------------------------------


def may_review(user):
    """Whether `user` reviews emergency access: an active staff account with the Administrator
    role, as read (held, for a decision)."""
    from accounts.roles import has_role

    return has_role(user, *REVIEW_ROLES)


def clean_outcome(outcome):
    if not isinstance(outcome, str) or outcome not in EmergencyOutcome.values:
        raise ValidationError({"outcome": OUTCOME_REQUIRED})
    return outcome


def clean_note(note):
    return _text(note, "note", limit=NOTE_LIMIT, required=NOTE_REQUIRED)


# The evidence a review form carries (review_evidence): signed under its own salt, so a value
# signed for anything else never passes, and valid for 8 hours from when the page was drawn (a
# shift; a reviewer who checks with the ward keeps the page open). Older, it is refused like a
# changed one: the page comes back with a fresh value and the note kept.
EVIDENCE_SALT = "emergency.review-evidence"
EVIDENCE_MAX_AGE = timedelta(hours=8)


def _evidence(use, reviewer_id, at=None):
    from .selectors import shown_to_reviewer

    reads, end = shown_to_reviewer(use, at)
    digest = hashlib.sha256(",".join(str(pk) for pk in reads).encode()).hexdigest()
    return {"use": use.pk, "reviewer": reviewer_id, "reads": digest, "end": end}


def review_evidence(use, reviewer, at=None):
    """The evidence the page of `use` issues `reviewer` with its review form: an opaque value,
    signed (django.core.signing, EVIDENCE_SALT), carrying the use's id, the reviewer's id, a digest
    of the listed reads' access-record ids (its size does not grow with the list) and how the use
    had ended (selectors.shown_to_reviewer), at `at` (default: this reading's clock). Only
    record_review reads it back."""
    return signing.dumps(_evidence(use, reviewer.pk, at), salt=EVIDENCE_SALT)


def _issued(shown, *, use_id, reviewer_id):
    """The evidence in `shown`, verified before anything is decided from it: signed by this
    application for review evidence, at most EVIDENCE_MAX_AGE old, for this use and this reviewer.
    Anything else is refused as changed (EVIDENCE_CHANGED)."""
    if not isinstance(shown, str) or not shown:
        raise ValidationError(EVIDENCE_CHANGED, code="changed")
    try:
        claim = signing.loads(shown, salt=EVIDENCE_SALT, max_age=EVIDENCE_MAX_AGE)
    except signing.BadSignature:  # altered, issued for something else, or too old
        raise ValidationError(EVIDENCE_CHANGED, code="changed") from None
    if (
        not isinstance(claim, dict)
        or set(claim) != {"use", "reviewer", "reads", "end"}
        or claim["use"] != use_id
        or claim["reviewer"] != reviewer_id
    ):
        raise ValidationError(EVIDENCE_CHANGED, code="changed")
    return claim


@transaction.atomic
def record_review(*, actor, use_id, outcome, note, shown):
    """Record the review of use `use_id` by `actor`, who was issued `shown` with the page
    (review_evidence, carried by the review form): the reads listed and whether and how the use had
    ended, signed for this use and this reviewer. Verified first (signature, age, use, reviewer);
    then, under the use's lock at the review's own clock, compared with what the use shows now.
    When anything does not match, nothing is recorded, the authority end included
    (EVIDENCE_CHANGED). Raises EmergencyUse.DoesNotExist, PermissionDenied when the account may not
    review, and ValidationError when the use is the account's own, still in force, reviewed
    already or changed since it was shown, the evidence was not issued to this reviewer for this
    use, or the outcome or note is refused."""
    _read_committed()
    outcome = clean_outcome(outcome)
    note = clean_note(note)
    if isinstance(use_id, bool) or not isinstance(use_id, int):
        raise EmergencyUse.DoesNotExist("No such use of emergency access.")
    current = _held(actor)
    if not may_review(current):
        raise PermissionDenied(NOT_A_REVIEWER)
    claim = _issued(shown, use_id=use_id, reviewer_id=current.pk)
    # Two reviews of one use take turns here.
    use = EmergencyUse.objects.select_for_update(of=("self",)).filter(pk=use_id).first()
    if use is None:
        raise EmergencyUse.DoesNotExist("No such use of emergency access.")
    if use.user_id == current.pk:
        raise ValidationError(OWN_USE)
    if EmergencyReview.objects.filter(use_id=use.pk).exists():
        raise ValidationError(ALREADY_REVIEWED)
    # Decided under the lock, at the one clock that names the review: an end saved before it is
    # seen and comes before it (emergency.access.decision_time).
    at = access.decision_time()
    over = EmergencyUse.objects.filter(access.has_ended(at), pk=use.pk).exists()
    if not over and EmergencyUse.objects.filter(access.eligible(), pk=use.pk).exists():
        raise ValidationError(STILL_IN_FORCE)
    # The reads that use's lock let finish are all committed: what the reviewer was shown must be
    # what the use shows now.
    if claim != _evidence(use, current.pk, at):
        raise ValidationError(EVIDENCE_CHANGED, code="changed")
    if not over:
        # A use whose account can no longer use emergency access gives nothing: it has ended. The
        # review records that end, at its own time, so the use cannot give again afterwards.
        EmergencyUseEnd.objects.create(
            use=use, ended_at=at, cause=EndCause.AUTHORITY, request_ref=current_request_id()
        )
        record_event(
            actor=current,
            action=ENDED,
            obj=use,
            after={"ended_at": at.isoformat(), "case": use.case_id, "cause": EndCause.AUTHORITY},
        )
    review = EmergencyReview.objects.create(
        use=use,
        reviewed_by=current,
        reviewer_name=name_of(current),
        reviewer_username=current.get_username(),
        reviewer_roles=roles_label(current),
        outcome=outcome,
        note=note,
        reviewed_at=at,
        request_ref=current_request_id(),
    )
    record_event(
        actor=current,
        action=REVIEWED,
        obj=use,
        # The note is narrative, audited as written (its help says to leave out patient
        # information).
        after={"outcome": outcome, "note": note, "reviewed_at": review.reviewed_at.isoformat()},
    )
    return review


# The laboratory's settings ---------------------------------------------------------------------


def may_change_settings(user):
    from accounts.roles import has_role

    return has_role(user, *SETTINGS_ROLES)


def clean_roles(roles):
    """The roles to tell, in ROLES order, each once; refused when one is not a laboratory role."""
    if not isinstance(roles, list | tuple):
        raise ValidationError({"notify_roles": "This value is not one this form offers."})
    chosen = list(roles)
    if any(not isinstance(role, str) or role not in ROLES for role in chosen):
        raise ValidationError({"notify_roles": "This value is not one this form offers."})
    return [role for role in ROLES if role in set(chosen)]


REASONS_REQUIRED = "Give at least one reason to choose from, or leave the time limit empty."


def clean_reasons(reasons):
    """The laboratory's reasons, each without the spaces around it, empty ones left out, in the
    order given. Refused: more than MAX_REASONS, one longer than REASON_MAX, the same reason
    twice (letter case aside)."""
    if not isinstance(reasons, list | tuple):
        raise ValidationError({"reasons": "This value is not one this form offers."})
    cleaned = []
    seen = set()
    for item in reasons:
        if not isinstance(item, str):
            raise ValidationError({"reasons": "This value is not one this form offers."})
        item = item.strip()
        if not item:
            continue
        if len(item) > REASON_MAX:
            raise ValidationError(
                {"reasons": f"Keep each reason to {REASON_MAX} characters or fewer."}
            )
        if item.casefold() in seen:
            raise ValidationError({"reasons": "Give each reason once."})
        seen.add(item.casefold())
        cleaned.append(item)
    if len(cleaned) > MAX_REASONS:
        raise ValidationError({"reasons": f"Give at most {MAX_REASONS} reasons."})
    return cleaned


def roles_text(roles):
    """ "Administrator, Laboratory supervisor", or "Nobody"."""
    return ", ".join(ROLE_LABELS[role] for role in ROLES if role in roles) or "Nobody"


@transaction.atomic
def save_settings(*, actor, minutes, notify_roles, reasons, expected_revision, reason):
    """Set the time limit (`minutes`, or None: emergency access cannot be started), the roles told
    when a use starts and the reasons a person chooses from, with a reason for the change.
    `expected_revision` is the revision the form showed (0 for settings never saved). Returns the
    settings; a save that changes nothing is refused. A use in force keeps the end and the reason it
    was given."""
    _read_committed()
    if minutes is not None:
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            raise ValidationError({"minutes": MINUTES_RANGE})
        if not MIN_MINUTES <= minutes <= MAX_MINUTES:
            raise ValidationError({"minutes": MINUTES_RANGE})
    notify_roles = clean_roles(notify_roles)
    reasons = clean_reasons(reasons)
    if minutes is not None and not notify_roles:
        raise ValidationError({"notify_roles": ROLES_REQUIRED})
    if minutes is not None and not reasons:
        raise ValidationError({"reasons": REASONS_REQUIRED})
    reason = _text(reason, "reason", limit=REASON_LIMIT, required="A reason is required.")
    expected_revision = _whole(expected_revision, "__all__")
    current = _held(actor)
    if not may_change_settings(current):
        raise PermissionDenied("Your role does not permit this action.")
    stored = _settings_for_update(shared=False)
    if revision_of(stored) != expected_revision:
        raise ValidationError(SETTINGS_STALE)
    if stored is None:
        stored = EmergencySettings(pk=1)
    new = stored._state.adding
    before = {
        "minutes": stored.minutes,
        "notify_roles": list(stored.notify_roles or []),
        "reasons": list(stored.reasons or []),
        "demonstration": bool(stored.is_demonstration),
    }
    after = {
        "minutes": minutes,
        "notify_roles": notify_roles,
        "reasons": reasons,
        "demonstration": False,
    }
    # Saving what is in force changes nothing; saving the demonstration values as they read makes
    # them the laboratory's own (they are no longer marked), which the history records.
    if before == after:
        raise ValidationError(NOTHING_CHANGED)
    stored.minutes = minutes
    stored.notify_roles = notify_roles
    stored.reasons = reasons
    stored.is_demonstration = False
    stored.revision = 1 if new else F("revision") + 1
    stored.save()
    stored.refresh_from_db()
    record_event(
        actor=current,
        action=SETTINGS_CHANGED,
        obj=stored,
        before=before,
        after=after,
        reason=reason,
    )
    return stored


# The demonstration seed ------------------------------------------------------------------------


@transaction.atomic
def seed_demonstration_settings(*, actor, minutes, notify_roles, reasons):
    """Save demonstration settings, marked as such, only when the laboratory never saved its own
    (emergency.seed). Returns the row created, or None when there were settings already."""
    _read_committed()
    current = _held(actor)
    stored = _settings_for_update(shared=False)
    if stored is not None:
        return None
    stored = EmergencySettings.objects.create(
        pk=1,
        minutes=minutes,
        notify_roles=clean_roles(notify_roles),
        reasons=clean_reasons(reasons),
        is_demonstration=True,
        revision=1,
    )
    record_event(
        actor=current,
        action=SETTINGS_CHANGED,
        obj=stored,
        before={"minutes": None, "notify_roles": [], "reasons": []},
        after={
            "minutes": stored.minutes,
            "notify_roles": stored.notify_roles,
            "reasons": stored.reasons,
            "demonstration": True,
        },
        reason="Demonstration seed: demonstration values",
    )
    return stored


@transaction.atomic
def seed_demonstration_use(
    *, person, reviewer, case, reason, explanation, minutes, started_at, ended_after, review
):
    """Record a past use of emergency access for the demonstration (emergency.seed), marked as a
    demonstration record, with its early end and its review when given, and their change events.
    Nothing when the person already has a use on the case. Returns the use, or None."""
    _read_committed()
    if EmergencyUse.objects.filter(user=person, case=case).exists():
        return None
    use = EmergencyUse.objects.create(
        user=person,
        user_name=name_of(person),
        user_username=person.get_username(),
        user_roles=roles_label(person),
        case=case,
        reason=reason,
        explanation=explanation,
        minutes=minutes,
        started_at=started_at,
        ends_at=started_at + timedelta(minutes=minutes),
        is_demonstration=True,
    )
    record_event(
        actor=person,
        action=STARTED,
        obj=use,
        after={
            "case": case.pk,
            "case_number": case.number,
            "reason": reason,
            "minutes": minutes,
            "started_at": use.started_at.isoformat(),
            "ends_at": use.ends_at.isoformat(),
            "demonstration": True,
        },
        reason=explanation,
    )
    ended_at = use.ends_at
    if ended_after is not None:
        ended_at = started_at + ended_after
        EmergencyUseEnd.objects.create(use=use, ended_at=ended_at)
        record_event(
            actor=person,
            action=ENDED,
            obj=use,
            after={"ended_at": ended_at.isoformat(), "case": case.pk, "demonstration": True},
        )
    if review is not None:
        outcome, note = review
        reviewed = EmergencyReview.objects.create(
            use=use,
            reviewed_by=reviewer,
            reviewer_name=name_of(reviewer),
            reviewer_username=reviewer.get_username(),
            reviewer_roles=roles_label(reviewer),
            outcome=outcome,
            note=note,
            reviewed_at=ended_at + timedelta(hours=3),
            is_demonstration=True,
        )
        record_event(
            actor=reviewer,
            action=REVIEWED,
            obj=use,
            after={
                "outcome": outcome,
                "note": note,
                "reviewed_at": reviewed.reviewed_at.isoformat(),
                "demonstration": True,
            },
        )
    return use
