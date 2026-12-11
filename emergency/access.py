"""Who may see a case's patient information, and by what: the explicit capability, or a use of
emergency access in force on that case (docs/safeguards.md, "Emergency access").

Who may use it. Staff the laboratory names hold "Can use emergency access"
(accounts.roles.EMERGENCY_CAPABILITY), given to a person or a role group in the admin console like
every capability; no role implies it, the Administrator role included. A client portal account
holds no capability. Staff who hold "Can view patient information" need none and cannot start one.

What a use gives. From its start until its time limit by the database's clock, or until the
person ends it (models.EmergencyUseEnd), what "Can view patient information" gives on that one
case's own page and nothing else: revealing the patient's name, the clinical age at collection
and each part's container label, and downloading the case's requisition files, each reveal an
access record marked with the use (core.access.note's `emergency_use`). Not the patient's page or
any of its details, no search by name, no other case, no grossing photographs, and no change.

When it stops. A use gives something only while the account may use emergency access, read as the
account is held in the transaction that decides (accounts.acting.hold_actor holds the grants of
every capability): taking the capability away (directly, from a role group, or by its last day
passing), taking the account's laboratory roles away or deactivating the account stops it at the
next reveal, whatever page is still open, and a reveal under way holds them until it commits.
The time limit is compared with the database's clock at the start of the deciding transaction
(accounts.grant_ends.TransactionTime). An early end waits for the reveals under way (they hold the
use FOR SHARE; ending it takes it FOR UPDATE) and every later reveal reads it under that lock.

Two readings, never mixed:

- `page_grant` decides what a page offers from the page's one reading (core.concurrency.
  one_reading) and the roles and capabilities read in it (core.lab_profile_views.menu_reading);
- `locked_grant` decides a reveal inside its transaction, after the acting account is held: the
  use is taken FOR SHARE and read once more under that lock.
"""

from django.db import connection
from django.db.models import DateTimeField, Exists, Func, OuterRef, Q, Value

from accounts.grant_ends import TransactionTime
from accounts.roles import EMERGENCY_CAPABILITY, ROLES, has_capability, has_role

from .models import EmergencySettings, EmergencyUse, EmergencyUseEnd

# The grant a check found: the capability itself, rather than a use.
BY_CAPABILITY = "capability"


def settings_row():
    """The laboratory's emergency access settings as they stand, or None (never saved)."""
    return EmergencySettings.objects.filter(pk=1).first()


def is_set_up(row):
    """Whether emergency access can be started under `row` (settings_row()): a time limit is set,
    someone is told and there are reasons to choose from. No row, or no time limit, means it
    cannot be started."""
    return (
        row is not None and row.minutes is not None and bool(row.notify_roles) and bool(row.reasons)
    )


def is_eligible(user):
    """An active staff account with a laboratory role that holds the capability, as it stands in
    this transaction (held, for a decision: accounts.acting.hold_actor)."""
    return (
        getattr(user, "pk", None) is not None
        and user.is_authenticated
        and user.is_active
        and user.client_id is None
        and has_role(user, *ROLES)
        and has_capability(user, EMERGENCY_CAPABILITY)
    )


def reading_is_eligible(user, roles, capabilities):
    """is_eligible from a page's reading of the account's roles and capabilities
    (core.lab_profile_views.menu_reading), so the page agrees with the rest of that reading."""
    return (
        getattr(user, "pk", None) is not None
        and user.is_active
        and user.client_id is None
        and bool(set(roles) & set(ROLES))
        and EMERGENCY_CAPABILITY in capabilities
    )


def ended_early():
    """A condition on a use: it was ended before its time limit (an EmergencyUseEnd exists)."""
    return Exists(EmergencyUseEnd.objects.filter(use=OuterRef("pk")))


def eligible():
    """A condition on a use: its account may use emergency access now (an active staff account
    with a laboratory role that holds the capability, directly while the grant has not ended, or
    through a group), read in the statement that asks. A use whose account may not gives nothing
    and counts as ended for its review; given back before the time limit and before a review, the
    use gives again until its time limit (the review records the end it found:
    services.record_review)."""
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group

    from accounts.roles import direct_grants

    account = get_user_model()
    grant = {
        "permission__codename": EMERGENCY_CAPABILITY,
        "permission__content_type__app_label": "accounts",
    }
    active_staff = Exists(
        account.objects.filter(pk=OuterRef("user_id"), is_active=True, client_id__isnull=True)
    )
    role = Exists(
        account.groups.through.objects.filter(user_id=OuterRef("user_id"), group__name__in=ROLES)
    )
    direct = Exists(direct_grants(user_id=OuterRef("user_id"), **grant))
    through_group = Exists(
        Group.permissions.through.objects.filter(group__user=OuterRef("user_id"), **grant)
    )
    return Q(active_staff) & Q(role) & (Q(direct) | Q(through_group))


def _moment(at):
    return TransactionTime() if at is None else Value(at, output_field=DateTimeField())


class StatementTime(Func):
    """The database's clock at the start of the current statement (statement_timestamp())."""

    template = "statement_timestamp()"
    output_field = DateTimeField()

    def __init__(self):
        super().__init__()


def in_force(at=None):
    """A condition on a use: in force at `at` (default: the database's clock at the start of this
    transaction): its time limit still to come and not ended early, and started (by `at`, or by the
    statement that reads it: a row dated ahead of the clock is never in force). Says nothing about
    whether its account may still use emergency access (eligible())."""
    started = StatementTime() if at is None else _moment(at)
    return Q(started_at__lte=started, ends_at__gt=_moment(at)) & ~ended_early()


def not_over(at=None):
    """A condition on a use: not over at `at` (default: the database's clock at the start of this
    transaction), and not ended early, whenever it started: a use another transaction recorded since
    counts, so a start that waited for another start of the same person on the same case starts
    nothing."""
    return Q(ends_at__gt=_moment(at)) & ~ended_early()


def has_ended(at=None):
    """A condition on a use: over at `at`, by its time limit or an early end."""
    return Q(ends_at__lte=_moment(at)) | ended_early()


def decision_time():
    """The database's clock now (statement_timestamp() of its own statement), read after the
    locks a decision takes: the one clock that names the moment of a reveal's decision, an end and
    a review, so that an end comes after the reveals it waited for and a review after the end it
    reviews."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT statement_timestamp()")
        return cursor.fetchone()[0]


def use_in_force(user, case_id):
    """The person's use in force on the case in this reading (the latest, should there be two), or
    None. Says nothing about whether the account may still use emergency access."""
    if getattr(user, "pk", None) is None or case_id is None:
        return None
    return (
        EmergencyUse.objects.filter(in_force(), user_id=user.pk, case_id=case_id)
        .order_by("-ends_at", "-pk")
        .first()
    )


def page_grant(user, case_id, *, viewer, roles, capabilities):
    """What lets the reader see the case's patient information, decided from the page's one
    reading: BY_CAPABILITY when `viewer` (the reading's patients.permissions.reading_may_see), the
    reader's use in force on the case while the reading says it may use emergency access, or
    None."""
    if viewer:
        return BY_CAPABILITY
    if not reading_is_eligible(user, roles, capabilities):
        return None
    return use_in_force(user, case_id)


def locked_grant(actor, case_id):
    """What lets `actor` (the acting account as held: accounts.acting.hold_actor) reveal the case's
    patient information now, decided inside the reveal's transaction: BY_CAPABILITY (core.
    patient_information.may_view), its use in force on the case while it may use emergency access,
    or None. The use is held FOR SHARE until the transaction ends and read once more under that
    lock, at the clock read after it (decision_time): an end saved meanwhile is seen, and an end or
    a review asked later waits for this reveal, its access record included (core.access.record_now
    in the same transaction). The use returned carries that clock as `decided_at`: the read's
    record is dated by it. Refused (RuntimeError) at an isolation stricter than READ COMMITTED,
    where the reading under the lock would come from a snapshot taken before it."""
    from core.concurrency import at_read_committed
    from core.patient_information import may_view
    from jobs.locks import share_lock

    if not connection.in_atomic_block:
        raise RuntimeError("Decide a reveal in its transaction; open one first.")
    if not at_read_committed():
        raise RuntimeError("Decide a reveal at READ COMMITTED isolation.")
    if actor is None or case_id is None:
        return None
    if may_view(actor):
        return BY_CAPABILITY
    if not is_eligible(actor):
        return None
    candidates = EmergencyUse.objects.filter(
        not_over(), user_id=actor.pk, case_id=case_id
    ).values_list("pk", flat=True)
    held = share_lock(EmergencyUse, list(candidates))
    if not held:
        return None
    # Read again under the lock, in new statements: an end committed while this waited counts.
    at = decision_time()
    use = EmergencyUse.objects.filter(in_force(at), pk__in=held).order_by("-ends_at", "-pk").first()
    if use is not None:
        # The decision's own clock: the read's access record is dated by it (core.access.
        # record_now), so a read given before the time limit is never dated after it.
        use.decided_at = at
    return use


def use_of(grant):
    """The use in a grant, or None."""
    return grant if isinstance(grant, EmergencyUse) else None


def use_id(grant):
    """The id of the use in a grant (core.access.note's `emergency_use`), or None."""
    use = use_of(grant)
    return use.pk if use is not None else None
