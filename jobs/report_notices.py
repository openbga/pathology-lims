"""Report-ready email for the ordering organization and explicitly shared portal copies.

One route per mailbox, ignoring case and surrounding spaces. A portal opt-out at any
participating organization wins over every route to the same address. At sign-out prefer
a reader, then a Results contact. A contact grants no access. Queue the recipient and
organization keys, the signed version's key, the case number and a fixed code only.
If addresses converge later, the first successful delivery counts for that mailbox.
"""

from ipaddress import ip_address
from string import whitespace
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email
from django.db.models import Exists, F, Func, OuterRef, Q, Value
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.acting import try_hold_access
from accounts.models import User
from cases.models import Case
from clients.models import (
    ClientContact,
    ClientSite,
    PortalAccess,
    ReportNoticePreference,
    Responsibility,
)
from clients.portal import grants_in_force
from core import demo
from core.concurrency import at_read_committed
from core.models import Lab
from reports.delivery_selectors import portal_pairs
from reports.models import ReportVersion, VersionKind

from . import outbox
from .locks import share_lock
from .models import Notice, NoticeStatus, NotSentReason
from .registry import REPORT_READY, REPORT_READY_EVENT


def mail_enabled(lab):
    return outbox.mail_enabled() and lab is not None and not demo.is_sealed(lab)


def _case(version_id):
    """No report content, identifiers or directory details are needed."""
    return (
        Case.objects.filter(report__versions__pk=version_id, cancelled_at__isnull=True)
        .only("number", "client_id", "site_id", "cancelled_at", "is_demonstration")
        .first()
    )


def _destinations(case, version_id):
    return {(case.client_id, case.site_id)} | portal_pairs(version_id)


def _directory(model, pairs):
    # Use the same trim set for matching, preference checks, markers and the envelope.
    trimmed = Func("email", Value(whitespace), function="BTRIM")
    return (
        model.objects.filter(client_id__in={client for client, _ in pairs}, is_active=True)
        .exclude(email="")
        .only("pk", "client_id", "email")
        .annotate(mailbox=Lower(trimmed))
        .order_by("pk")
    )


@sensitive_variables()
def _recipients(pairs, accounts, contacts, *, target=None):
    """Select both audiences in bulk. A free-text contact role is never a responsibility."""
    # Match the exact organization and site together. A site-less destination can
    # only use a whole-organization grant or a contact serving the whole organization.
    sites = Q(pk__in=[])
    for client_id, site_id in pairs:
        if site_id is not None:
            sites |= Q(client_id=client_id, sites__pk=site_id)
    sites &= Q(sites__client_id=F("client_id"), sites__is_active=True)
    readers = grants_in_force(OuterRef("client_id")).filter(
        Q(whole_organization=True) | sites, user_id=OuterRef("pk")
    )
    accounts = accounts.annotate(
        reader=Exists(readers), enabled=F("report_notice_preference__enabled")
    )
    contacts = contacts.filter(
        Q(sites__isnull=True) | sites, responsibilities__contains=[Responsibility.RESULTS]
    ).distinct()

    routes, blocked = {}, set()
    for account in accounts:
        if account.enabled is False:
            blocked.add(account.mailbox)
        elif account.reader and (target is None or target.recipient_id == account.pk):
            routes.setdefault(account.mailbox, account)
    for contact in contacts:
        if target is None or target.contact_id == contact.pk:
            routes.setdefault(contact.mailbox, contact)
    for key, person in routes.items():
        if key in blocked:
            continue
        try:
            validate_email(person.email.strip(whitespace))
        except ValidationError:
            continue
        yield person


@sensitive_variables()
def record_notices(version_id):
    """Called in sign-out, after its writes, while it holds the case and laboratory."""
    case = _case(version_id)
    off = case.is_demonstration or not mail_enabled(Lab.objects.filter(pk=1).first())
    pairs = _destinations(case, version_id)
    accounts = _directory(User, pairs)
    contacts = _directory(ClientContact, pairs)
    waiting = []
    for person in _recipients(pairs, accounts, contacts):
        notice = outbox.record(
            recipient=person if isinstance(person, User) else None,
            contact=person if isinstance(person, ClientContact) else None,
            report_client_id=person.client_id,
            topic=REPORT_READY,
            object_id=version_id,
            reference=case.number,
            events=[REPORT_READY_EVENT],
            mail_off=off,
        )
        if notice.status == NoticeStatus.WAITING:
            waiting.append(notice.pk)
    outbox.send_after_commit(waiting)


def _hold_mailbox(accounts, contacts):
    """Hold all current paths to this mailbox until send, including the parents that
    serialize grant, site and preference changes even when a link or choice is absent."""
    users = list(accounts.values_list("pk", flat=True))
    if users and not try_hold_access(users):
        raise outbox.Busy
    share_lock(User, users, nowait=True)
    share_lock(ReportNoticePreference, users, nowait=True)
    accesses = share_lock(
        PortalAccess,
        PortalAccess.objects.filter(user_id__in=users).values_list("pk", flat=True),
        nowait=True,
    )
    grants = PortalAccess.sites.through
    share_lock(
        grants,
        grants.objects.filter(portalaccess_id__in=accesses).values_list("pk", flat=True),
        nowait=True,
    )
    people = share_lock(ClientContact, contacts.values_list("pk", flat=True), nowait=True)
    sites = ClientContact.sites.through
    share_lock(
        sites,
        sites.objects.filter(clientcontact_id__in=people).values_list("pk", flat=True),
        nowait=True,
    )
    return users, people


@sensitive_variables()
def _recipient(notice, case, pairs):
    """Resolve a current address through its recipient, never from an outbox value.
    Repeat the selection after locking. A competing address change leaves this attempt
    for a fresh reading if it brought a new row into the decision."""
    accounts = _directory(User, pairs)
    contacts = _directory(ClientContact, pairs)
    # Legacy notices can only use the ordering route. Check mailbox opt-outs in
    # all participating organizations even when the recipient is limited to one.
    client_id = notice.report_client_id
    if client_id is None:
        client_id = case.client_id
        pairs = {(case.client_id, case.site_id)}
    if notice.recipient_id:
        target = accounts.filter(pk=notice.recipient_id, client_id=client_id)
    else:
        target = contacts.filter(pk=notice.contact_id, client_id=client_id)
    mailbox = target.values("mailbox")[:1]
    accounts = accounts.filter(mailbox=mailbox)
    contacts = contacts.filter(mailbox=mailbox)
    users, people = _hold_mailbox(accounts, contacts)
    if users != list(accounts.values_list("pk", flat=True)) or people != list(
        contacts.values_list("pk", flat=True)
    ):
        raise outbox.Busy
    # A peer's opt-out blocks delivery. A new or still-waiting peer cannot displace the
    # queued recipient, even if they now share a mailbox.
    routes = _recipients(
        pairs, accounts.filter(pk__in=users), contacts.filter(pk__in=people), target=notice
    )
    return next(routes, None)


@sensitive_variables()
def _delivery_marker(version_id, mailbox):
    """Check the mailbox that received each copy, regardless of later directory edits.
    A marker identifies an address only within this version. Keep it only after success."""
    markers = [
        salted_hmac(
            "jobs.report_notices.mailbox",
            f"{version_id}:{mailbox}",
            secret=secret,
            algorithm="sha256",
        ).hexdigest()
        for secret in [settings.SECRET_KEY, *settings.SECRET_KEY_FALLBACKS]
    ]
    if Notice.objects.filter(
        topic=REPORT_READY,
        object_id=version_id,
        status=NoticeStatus.SENT,
        mailbox_marker__in=markers,
    ).exists():
        return None
    return markers[0]


class InvalidPortalOrigin(Exception):
    """Scheduled jobs shows this class name only. Correct the origin before the next retry."""


@sensitive_variables()
def _portal_url():
    """Only a public origin and the portal home path. Never mail credentials or a query."""
    origin = outbox.base_url()
    try:
        URLValidator(schemes=["https"])(origin)
        parts = urlsplit(origin)
        host = (parts.hostname or "").rstrip(".").lower()
        port = parts.port
    except ValueError, ValidationError:
        raise InvalidPortalOrigin from None
    try:
        address = ip_address(host)
    except ValueError:
        local = host == "localhost" or host.endswith(".localhost")
    else:
        local = not address.is_global or address.is_multicast
    if (
        local
        or port == 0
        or parts.username is not None
        or parts.path
        or "?" in origin
        or "#" in origin
    ):
        raise InvalidPortalOrigin
    return origin + reverse("portal:home")


@sensitive_variables()
def prepare(notice):
    """Recheck the signature, scope, responsibility, preference and address on every attempt."""
    if notice.events != [REPORT_READY_EVENT] or notice.data:
        return None
    if not at_read_committed():
        raise outbox.Busy
    # Serialize attempts for this version until the successful delivery marker commits.
    # A competing worker defers without a counted attempt and rechecks current eligibility.
    version = (
        ReportVersion.objects.select_for_update(no_key=True, nowait=True, of=("self",))
        .filter(pk=notice.object_id)
        .values_list("report__case_id", "kind")
        .first()
    )
    if version is None:
        return None
    case_id, kind = version
    if not share_lock(Case, [case_id], nowait=True):
        return None
    case = _case(notice.object_id)
    if case is None or case.number != notice.reference:
        return None
    share_lock(Lab, [1], nowait=True)
    laboratory = Lab.objects.filter(pk=1).first()
    if case.is_demonstration or not mail_enabled(laboratory):
        return NotSentReason.MAIL_OFF
    # The case lock excludes withdrawals through send. Scope comes from the signed
    # version, while the grants and sites it can currently reach remain live.
    pairs = _destinations(case, notice.object_id)
    share_lock(ClientSite, [site for _, site in pairs], nowait=True)
    person = _recipient(notice, case, pairs)
    if person is None:
        return None
    marker = _delivery_marker(notice.object_id, person.mailbox)
    if marker is None:
        return None
    if kind == VersionKind.ADDENDUM:
        subject, opening = "Addendum ready", "An addendum is ready"
    elif kind == VersionKind.AMENDMENT:
        subject, opening = "Report amended", "A report was amended"
    else:
        subject, opening = "Report ready", "A report is ready"
    return outbox.Prepared(
        to=person.email.strip(whitespace),
        mailbox_marker=marker,
        subject=f"{outbox.lab_name()} — {subject}",
        body=(f"{opening} for case {case.number}.\n\nSign in to the portal at {_portal_url()}\n"),
        event=REPORT_READY_EVENT,
    )
