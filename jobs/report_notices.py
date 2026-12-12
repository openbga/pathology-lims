"""Report-ready email for the ordering organization.

One route per mailbox, ignoring case and surrounding spaces. A portal opt-out at that
organization wins over every route to the same address. At sign-out prefer a reader, then
a Results contact. A contact is independent of any linked account and grants no access.
Only recipient keys, the signed version's key, the case number and a fixed code are queued.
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
from clients.portal_cases import grants_for_case
from core import demo
from core.concurrency import at_read_committed
from core.models import Lab
from reports.models import ReportVersion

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


def _directory(model, client_id):
    # Use the same trim set for matching, preference checks, markers and the envelope.
    trimmed = Func("email", Value(whitespace), function="BTRIM")
    return (
        model.objects.filter(client_id=client_id, is_active=True)
        .exclude(email="")
        .only("pk", "email")
        .annotate(mailbox=Lower(trimmed))
        .order_by("pk")
    )


@sensitive_variables()
def _recipients(case, accounts, contacts, *, target=None):
    """Select both audiences in bulk. A free-text contact role is never a responsibility."""
    readers = grants_for_case(case).filter(user_id=OuterRef("pk"))
    accounts = accounts.annotate(
        reader=Exists(readers), enabled=F("report_notice_preference__enabled")
    )
    serves = Q(sites__isnull=True)
    if case.site_id is not None:
        serves |= Q(sites__pk=case.site_id, sites__client_id=case.client_id, sites__is_active=True)
    contacts = contacts.filter(serves, responsibilities__contains=[Responsibility.RESULTS])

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
    accounts = _directory(User, case.client_id)
    contacts = _directory(ClientContact, case.client_id)
    waiting = []
    for person in _recipients(case, accounts, contacts):
        notice = outbox.record(
            recipient=person if isinstance(person, User) else None,
            contact=person if isinstance(person, ClientContact) else None,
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
def _recipient(notice, case):
    """Resolve a current address through its recipient, never from an outbox value.
    Repeat the selection after locking. A competing address change leaves this attempt
    for a fresh reading if it brought a new row into the decision."""
    accounts = _directory(User, case.client_id)
    contacts = _directory(ClientContact, case.client_id)
    if notice.recipient_id:
        target = accounts.filter(pk=notice.recipient_id)
    else:
        target = contacts.filter(pk=notice.contact_id)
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
        case, accounts.filter(pk__in=users), contacts.filter(pk__in=people), target=notice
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
        .values_list("pk", "report__case_id")
        .first()
    )
    if version is None or not share_lock(Case, [version[1]], nowait=True):
        return None
    case = _case(notice.object_id)
    if case is None or case.number != notice.reference:
        return None
    share_lock(Lab, [1], nowait=True)
    laboratory = Lab.objects.filter(pk=1).first()
    if case.is_demonstration or not mail_enabled(laboratory):
        return NotSentReason.MAIL_OFF
    share_lock(ClientSite, [case.site_id], nowait=True)
    person = _recipient(notice, case)
    if person is None:
        return None
    marker = _delivery_marker(notice.object_id, person.mailbox)
    if marker is None:
        return None
    return outbox.Prepared(
        to=person.email.strip(whitespace),
        mailbox_marker=marker,
        subject=f"{outbox.lab_name()} — Report ready",
        body=(
            f"A report is ready for case {case.number}.\n\n"
            f"Sign in to the portal at {_portal_url()}\n"
        ),
        event=REPORT_READY_EVENT,
    )
