"""The current authority for a connection and its content-free event history.

Ported from OpenBGA Lab Ops (assistants.base). Staff accounts only: connections for client portal
accounts are being explored (docs/roadmap.md).
"""

import hashlib
from datetime import timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.db import connection as database
from django.utils import timezone

from accounts.compromised import is_marked
from accounts.roles import ROLES
from core import demo, second_factor
from core.models import AuditEvent
from jobs.actor import is_system_account

from .models import Activity, Policy

POLICY_LOCK = (19574, 0)


def current_policy():
    """Never create settings as a side effect of visiting a public address."""
    return Policy.objects.filter(pk=1).first() or Policy()


def hold_policy(writing=False):
    """Connections hold the shared gate until the response and its record are ready.

    The gate covers the initially absent policy, client registrations and changes to
    the list of metadata hosts. Take any actor gates before this one. Writers can
    end grants under this lock without taking the recipients' account gates.
    """
    if not database.in_atomic_block:
        raise RuntimeError("The assistant policy gate needs an open transaction.")
    mode = "pg_advisory_xact_lock" if writing else "pg_advisory_xact_lock_shared"
    with database.cursor() as cursor:
        cursor.execute(f"SELECT {mode}(%s, %s)", POLICY_LOCK)
    return current_policy()


def origin():
    """A fixed issuer. Never base an audience or a callback on an incoming Host header."""
    value = settings.PUBLIC_URL.rstrip("/")
    if not value.isascii() or any(ord(c) < 33 or c in "\\?#@" for c in value):
        return ""
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.path
            or parsed.port == 0
            or parsed.netloc.endswith(":")
        ):
            return ""
    except ValueError:
        return ""
    return "https://" + parsed.netloc.lower()


def resource():
    root = origin()
    return f"{root}/mcp" if root else ""


def demo_allows(client_id):
    # A demonstration stays a demonstration if its seal cannot be verified after
    # a key change. Checking the recorded seal event also avoids reading any secret.
    return (
        client_id in settings.ASSISTANT_DEMO_CLIENTS
        or not AuditEvent.objects.filter(
            action=demo.SEAL_ACTION, object_type="core.lab", object_id="1"
        ).exists()
    )


def eligible(user, policy):
    """The grant is tied to one currently authorized account, never a browser session."""
    if not policy.is_enabled or not user or not user.pk or not user.is_active:
        return False
    if is_system_account(user) or is_marked(user.pk):
        return False
    if second_factor.requires(user) and not second_factor.has_second_factor(user):
        return False
    if user.client_id is not None:
        return False
    # The administrator decides who may connect by actual group membership. Being
    # able to do a supervisor's work does not grant a supervisor's connection.
    return user.groups.filter(name__in=set(ROLES).intersection(policy.roles)).exists()


def password_digest(user):
    """A digest of the account's stored password hash (itself a salted hash), never the password."""
    return hashlib.sha256((user.password or "").encode()).hexdigest()


def revocation_marks(user):
    """The newest deactivation and compromised-password records of the account, by id (0 for
    none): an approval keeps them, and a later one of either ends the connection (revoked). Ids,
    not times, so a clock difference between the application and the database cannot hide one."""
    from django.db.models import Max

    from accounts.models import CompromisedPassword, Deactivation

    deactivated = Deactivation.objects.filter(user_id=user.pk).aggregate(last=Max("pk"))["last"]
    marked = CompromisedPassword.objects.filter(user_id=user.pk).aggregate(last=Max("pk"))["last"]
    return deactivated or 0, marked or 0


def revoked(connection):
    """Why something since the approval ends the connection for good, as it ends the account's
    sessions (accounts.models.User), or "": the account is inactive or was deactivated after the
    approval (even if active again), its password was marked as compromised after the approval
    (even if the mark was lifted since), or its stored password changed (a new password, or a
    hash the sign-in upgraded, which ends its sessions too). `connection.user` is the held
    account."""
    user = connection.user
    deactivated, marked = revocation_marks(user)
    if not user.is_active or deactivated > connection.deactivation_seen:
        return "The account was deactivated after the approval."
    if marked > connection.compromised_seen:
        return "The account's password was marked as compromised after the approval."
    if connection.password_digest != password_digest(user):
        return "The account's stored password changed after the approval."
    return ""


def live_until(connection, policy):
    return min(
        connection.expires_at,
        connection.approved_at + timedelta(days=policy.lifetime_days),
        (connection.last_used_at or connection.approved_at) + timedelta(days=policy.idle_days),
    )


def record(
    action,
    *,
    outcome=Activity.Outcome.ALLOWED,
    connection=None,
    account=None,
    actor=None,
    client_name="",
    operation="",
    row_count=None,
    classes=(),
):
    """Only identifiers, codes and counts. All labels come from allowed registrations or code."""
    if not database.in_atomic_block:
        raise RuntimeError("An assistant activity belongs to the transaction that handled it.")
    if connection is not None:
        account = connection.user
        client_name = connection.client_name
    if account is None and actor is None:
        # Nothing to attribute it to: an unauthenticated request leaves only its access-log line
        # (core.request_logging), so anyone on the network cannot fill this append-only history.
        return None
    return Activity.objects.create(
        connection=connection,
        account=account,
        actor=actor or (account if action != Activity.Action.ENDED else None),
        client_name=client_name,
        action=action,
        outcome=outcome,
        operation=operation,
        row_count=row_count,
        classes=sorted(set(classes)),
    )


def end(connection, *, actor=None, reason):
    """The caller has authorized and locked this connection under the policy gate."""
    if connection.ended_at is not None:
        return False
    if not database.in_atomic_block:
        raise RuntimeError("End a connection with its audit record.")
    connection.ended_at = timezone.now()
    connection.ended_by = actor
    connection.end_reason = reason
    connection.save(update_fields=["ended_at", "ended_by", "end_reason"])
    record(Activity.Action.ENDED, connection=connection, actor=actor)
    return True
