"""The client portal: the pages a client portal account sees.

Every query starts from the signed-in account's own organization (`user.client_id`). A case
can belong to its scope through an order or an explicit portal copy. A record outside that
scope is indistinguishable from a missing one (404). Staff accounts are refused (403).
"""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, OuterRef, Q
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from core.concurrency import one_reading, reading_account, record_token
from core.dashboards import laboratory_time
from core.lab_profile import logo_facts
from core.models import Lab

from .models import ClientContact, ClientSite, PortalAccess
from .permissions import require_client
from .report_preferences import change_preference, preference_for


def client_required(view):
    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        require_client(request.user)
        return view(request, *args, **kwargs)

    return wrapper


def client_read(view):
    """Reload and authorize the account, select and render in one database snapshot."""

    @transaction.non_atomic_requests
    @client_required
    @wraps(view)
    def read(request, *args, **kwargs):
        with one_reading():
            require_client(reading_account(request))
            return view(request, *args, **kwargs)

    return read


def client_scope(queryset, user, field="client_id"):
    """`queryset` narrowed to the account's own organization; never broadened."""
    return queryset.filter(**{field: user.client_id})


def grants_in_force(client_id):
    """The same organization and grant clock for a portal read and its reverse lookup."""
    from accounts.grant_ends import in_force

    return PortalAccess.objects.filter(client_id=client_id).filter(in_force())


def readers(client, site):
    """The grants that let an active portal account open a record of an organization and site, for
    an outer query whose row names them in the fields `client` and `site`. The reverse of
    clients.portal_cases: the whole organization, or that site while it is active."""
    at_site = Q(sites__pk=OuterRef(site), sites__client_id=F("client_id"), sites__is_active=True)
    return grants_in_force(OuterRef(client)).filter(
        Q(whole_organization=True) | at_site,
        user__client_id=F("client_id"),
        user__is_active=True,
    )


def current_access(user):
    """The account's effective portal grant, or None.

    None for an account that is not an active portal account, has no access record, holds
    access granted for another organization (it was moved: PortalAccess.applies_to), holds an
    access that has ended (its end, PortalAccess.ends_at, has passed by the database's clock at the
    start of the transaction: accounts.grant_ends), or holds an access that grants nothing
    (neither the whole organization nor any site, as after a reset). Every portal read that
    depends on scope uses this. Without a grant an account sees no sites, cases or reports.
    Its organization details and active contacts serving the whole organization stay visible.
    """
    if not user.is_authenticated or user.client_id is None or not user.is_active:
        return None
    access = (
        grants_in_force(user.client_id)
        .filter(user=user, user__client_id=user.client_id, user__is_active=True)
        .first()
    )
    if access is None or not access.applies_to(user):
        return None
    if not access.whole_organization and not access.sites.exists():
        return None
    return access


def access_and_sites(user):
    """Resolve the grant once for both the organization and its active sites."""
    access = current_access(user)
    if access is None:
        return None, ClientSite.objects.none()
    sites = client_scope(ClientSite.objects.filter(is_active=True), user)
    if not access.whole_organization:
        sites = sites.filter(pk__in=access.sites.values("pk"))
    return access, sites


def portal_sites(user):
    """Active sites of the account's organization that it may see: all of them with a
    whole-organization grant, the listed ones with a site grant, none without a grant."""
    return access_and_sites(user)[1]


def portal_contacts(user):
    """Active contacts of the account's organization that it may see: all of them with a
    whole-organization grant; otherwise the contacts who serve the whole organization (no sites
    listed) and, with listed sites, those who serve one of them."""
    contacts = client_scope(ClientContact.objects.filter(is_active=True), user)
    access = current_access(user)
    if access is not None and access.whole_organization:
        return contacts
    serves = Q(sites__isnull=True)
    if access is not None:
        serves |= Q(sites__in=access.sites.values("pk"))
    return contacts.filter(serves).distinct()


@never_cache
@client_read
@require_safe
def home(request):
    from jobs.report_notices import mail_enabled

    from .portal_work import work_for

    user = request.user
    client = user.client
    grant, sites = access_and_sites(user)
    sites = list(sites.order_by("name", "pk"))
    now = timezone.now()
    work = work_for(user, now) if grant and (grant.whole_organization or sites) else None
    laboratory = Lab.objects.filter(pk=1).first()
    preference = preference_for(user)
    return render(
        request,
        "clients/portal/home.html",
        {
            "page_title": client.name,
            "client": client,
            "sites": sites,
            "access": grant,
            "contacts": portal_contacts(user).order_by("name", "pk"),
            "work": work,
            "calculated_at": now,
            "calculated_text": laboratory_time(now),
            "logo": logo_facts(laboratory),
            "report_notices": preference.enabled,
            "report_notice_state": record_token(preference),
            "report_mail_enabled": mail_enabled(laboratory),
        },
    )


@never_cache
@client_required
@require_POST
def report_notices(request):
    try:
        enabled = change_preference(actor=request.user, expected=request.POST.get("original_state"))
    except ValidationError:
        messages.error(
            request, "Report notices were not changed. Check the current setting and try again."
        )
    else:
        state = "on" if enabled else "off"
        messages.success(request, f"Report notices are now {state} for your account.")
    return redirect("portal:home")
