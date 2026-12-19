"""Administrator changes to assistant access (ported from OpenBGA Lab Ops, assistants.policy).

They share one lock and revision with approvals and calls (assistants.base.hold_policy). Each takes
a reason and is recorded with its before and after values. A change never revives a connection:
switching access off ends every connection, and removing a role, a host, an assistant or one of
its return addresses, or shortening a limit, ends the connections it no longer allows. Switching
case work off for an assistant, or changing or clearing its agreement statement, ends the
connections approved for case work through it; switching its clinical text or patient identity off
ends those approved for it. Both need case work: clearing case work, or Active, clears them too.
"""

from urllib.parse import urlsplit

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.utils import timezone

from accounts.acting import hold_actor
from accounts.models import User
from accounts.roles import ROLES, require_role
from core.audit import record_event

from . import base, clients
from .models import Client, Connection, Policy

POLICY_ACTION = "assistants.policy_changed"
CLIENT_ACTION = "assistants.client_changed"
POLICY_FIELDS = (
    "is_enabled",
    "roles",
    "metadata_hosts",
    "lifetime_days",
    "idle_days",
    "calls_per_minute",
)
CLIENT_FIELDS = (
    "client_id",
    "name",
    "redirect_uris",
    "is_active",
    "agreement",
    "case_work",
    "clinical_text",
    "patient_identity",
)


def values(obj, fields):
    return {key: getattr(obj, key) for key in fields}


def _begin(actor, reason):
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied
    require_role(current, "admin")
    if not (reason or "").strip():
        raise ValidationError({"reason": "Give a reason for this change."})
    return current, base.hold_policy(writing=True)


def _check_revision(revision, expected):
    if revision != expected:
        raise ValidationError(
            "These settings changed while the form was open. Your input has been kept. "
            "Reopen the form to compare the new settings before saving."
        )


def _check_flags(new, *fields):
    for field in fields:
        if not isinstance(new[field], bool):
            raise ValidationError({field: "Choose yes or no."})


def _checked(field, validate, value):
    try:
        return validate(value)
    except ValidationError as exc:
        raise ValidationError({field: exc.messages}) from exc


def _addresses(field, validate, entries):
    return list(dict.fromkeys(_checked(field, validate, entry) for entry in entries))


def _changes_for_policy(new):
    _check_flags(new, "is_enabled")
    result = {key: new[key] for key in POLICY_FIELDS}
    if set(new["roles"]).difference(ROLES):
        raise ValidationError({"roles": "Select only listed choices."})
    result["roles"] = [value for value in ROLES if value in new["roles"]]
    result["metadata_hosts"] = _addresses(
        "metadata_hosts", clients.check_host, new["metadata_hosts"]
    )
    for key, low, high in (
        ("lifetime_days", 1, 90),
        ("idle_days", 1, 30),
        ("calls_per_minute", 1, 2147483647),
    ):
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValidationError({key: f"Enter a whole number from {low} to {high}."})
    return result


def _open_connections():
    return (
        Connection.objects.select_for_update(of=("self",))
        .select_related("user")
        .filter(ended_at=None)
        .order_by("pk")
    )


def _apply_limits(actor, policy, before, reason):
    """Never revive a connection when restoring a role, host or time limit."""
    open_rows = _open_connections()
    if not policy.is_enabled:
        for row in open_rows:
            base.end(row, actor=actor, reason=reason)
        return
    removed_roles = set(before["roles"]).difference(policy.roles)
    removed_hosts = set(before["metadata_hosts"]).difference(policy.metadata_hosts)
    limits_changed = any(
        before[key] != getattr(policy, key) for key in ("idle_days", "lifetime_days")
    )
    if not (removed_roles or removed_hosts or limits_changed):
        return
    old = Policy(**before)
    if removed_roles:
        allowed = User.objects.filter(client=None, groups__name__in=policy.roles)
        open_rows = open_rows.annotate(
            allowed=models.Exists(allowed.filter(pk=models.OuterRef("user_id")))
        )
    now = timezone.now()
    for row in open_rows:
        if (
            (removed_roles and not row.allowed)
            or (
                removed_hosts
                and row.registration_id is None
                and urlsplit(row.client_id).hostname in removed_hosts
            )
            or (
                limits_changed
                and now >= min(base.live_until(row, old), base.live_until(row, policy))
            )
        ):
            base.end(row, actor=actor, reason=reason)


@transaction.atomic
def save_policy(*, actor, expected_revision, new, reason):
    current, policy = _begin(actor, reason)
    _check_revision(policy.revision, expected_revision)
    before = values(policy, POLICY_FIELDS)
    after = _changes_for_policy(new)
    if before == after:
        return False
    for key, value in after.items():
        setattr(policy, key, value)
    policy.changed_by = current
    policy.revision += 1
    policy.full_clean()
    policy.save()
    _apply_limits(current, policy, before, reason.strip())
    record_event(
        actor=current,
        action=POLICY_ACTION,
        obj=policy,
        before=before,
        after=after,
        reason=reason.strip(),
    )
    return True


def _registration(client):
    """A registration's values as History keeps them: the agreement, who recorded it and when."""
    return {
        **values(client, CLIENT_FIELDS),
        "agreed_by": client.agreed_by_id,
        "agreed_at": client.agreed_at.isoformat() if client.agreed_at else None,
    }


def _agreement(client, new, current):
    """Record the statement as given, with who gave it and when; refuse case work without it.
    Clinical text and patient identity go with case work: without case work they are off."""
    statement = new["agreement"]
    if not isinstance(statement, str) or len(statement.strip()) > 2000:
        raise ValidationError({"agreement": "Enter at most 2000 characters."})
    statement = statement.strip()
    # Blocking an assistant never waits on its case work: clearing Active clears it too.
    case_work = new["case_work"] and new["is_active"]
    if case_work and not statement:
        raise ValidationError(
            {"agreement": "Record the written agreement before switching case work on."}
        )
    if client.agreement != statement:
        client.agreement = statement
        client.agreed_by = current if statement else None
        client.agreed_at = timezone.now() if statement else None
    client.case_work = case_work
    client.clinical_text = new["clinical_text"] and case_work
    client.patient_identity = new["patient_identity"] and case_work


@transaction.atomic
def save_client(*, actor, pk, expected_revision, new, reason):
    current, policy = _begin(actor, reason)
    if pk is None:
        client = Client(revision=0)
        before = {}
    else:
        client = Client.objects.select_for_update().get(pk=pk)
        before = _registration(client)
    _check_revision(client.revision, expected_revision)
    _check_flags(new, "is_active", "case_work", "clinical_text", "patient_identity")
    client_id = _checked("client_id", clients.check_id, new["client_id"])
    if pk is not None and client_id != client.client_id:
        raise ValidationError("Register a new assistant to use another client ID.")
    if pk is None and Client.objects.filter(client_id=client_id).exists():
        raise ValidationError({"client_id": "An assistant already has this client ID."})
    client.client_id = client_id
    client.name = _checked("name", clients.check_name, new["name"])
    client.redirect_uris = _addresses("redirect_uris", clients.check_redirect, new["redirect_uris"])
    if not client.redirect_uris:
        raise ValidationError({"redirect_uris": "Enter at least one return address."})
    client.is_active = new["is_active"]
    _agreement(client, new, current)
    after = _registration(client)
    if before == after:
        return False
    client.changed_by = current
    client.revision += 1
    client.full_clean()
    client.save()
    # Even an edit to one registration invalidates an approval page drawn before it.
    policy.revision += 1
    if policy._state.adding:
        policy.changed_by = current
        policy.save()
    else:
        policy.save(update_fields=["revision"])
    for row in _open_connections().filter(client_id=client_id):
        if (
            not client.is_active
            or row.registration_id != client.pk
            or row.client_name != client.name
            or row.redirect_uri not in client.redirect_uris
            or (
                row.case_work
                and (not client.allows_case_work or before.get("agreement") != client.agreement)
            )
            or (row.clinical_text and not client.allows_clinical_text)
            or (row.patient_identity and not client.allows_patient_identity)
        ):
            base.end(row, actor=current, reason=reason.strip())
    record_event(
        actor=current,
        action=CLIENT_ACTION,
        obj=client,
        before=before,
        after=after,
        reason=reason.strip(),
    )
    return True
