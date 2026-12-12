"""The client portal: the pages a client portal account sees.

Every query starts from the signed-in account's own client organization (`user.client_id`); a
record of another organization is indistinguishable from a missing one (404). Staff accounts are
refused (403). Feature apps add portal pages with `client_required` and the same scoping.
"""

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from core.concurrency import one_reading, reading_account
from core.dashboards import laboratory_time
from core.lab_profile import logo_facts
from core.models import Lab

from .models import ClientContact, ClientSite, PortalAccess


def _require_client(user):
    if user.client_id is None or not user.is_active:
        raise PermissionDenied("The client portal is for client accounts.")


def client_required(view):
    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        _require_client(request.user)
        return view(request, *args, **kwargs)

    return wrapper


def client_read(view):
    """Reload and authorize the account, select and render in one database snapshot."""

    @transaction.non_atomic_requests
    @client_required
    @wraps(view)
    def read(request, *args, **kwargs):
        with one_reading():
            _require_client(reading_account(request))
            return view(request, *args, **kwargs)

    return read


def client_scope(queryset, user, field="client_id"):
    """`queryset` narrowed to the account's own organization; never broadened."""
    return queryset.filter(**{field: user.client_id})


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
    from accounts.grant_ends import in_force

    if not user.is_authenticated or user.client_id is None or not user.is_active:
        return None
    access = (
        PortalAccess.objects.filter(user=user, client_id=user.client_id).filter(in_force()).first()
    )
    if access is None or not access.applies_to(user):
        return None
    if not access.whole_organization and not access.sites.exists():
        return None
    return access


def portal_sites(user):
    """Active sites of the account's organization that it may see: all of them with a
    whole-organization grant, the listed ones with a site grant, none without a grant."""
    sites = client_scope(ClientSite.objects.filter(is_active=True), user)
    access = current_access(user)
    if access is None:
        return sites.none()
    if access.whole_organization:
        return sites
    return sites.filter(pk__in=access.sites.values("pk"))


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
    from .portal_work import work_for

    user = request.user
    client = user.client
    grant = current_access(user)
    sites = list(portal_sites(user).order_by("name", "pk"))
    now = timezone.now()
    work = work_for(user, now) if grant and (grant.whole_organization or sites) else None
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
            "logo": logo_facts(Lab.objects.filter(pk=1).first()),
        },
    )
