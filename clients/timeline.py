"""The per-client timeline: one feed, newest first, of the changes to an organization, its sites,
its contacts and its portal accounts' access, from the change history (core.models.AuditEvent).

Feature work that keeps records for an organization (submissions, reports) adds its own kinds
here and merges its rows into the feed, reading them only through its own staff selectors so that
nothing a reader may not open appears. The feed is ordered by (time, id as text), which keeps
pagination stable when items share a timestamp.
"""

from django.core.paginator import Paginator
from django.db.models import CharField, Q
from django.db.models.functions import Cast

from core.models import AuditEvent

from .models import ClientContact, ClientSite, PortalAccess

PAGE_SIZE = 25

KINDS = (
    ("organization", "Organization"),
    ("sites", "Sites"),
    ("contacts", "Contacts"),
    ("portal", "Portal access"),
)
KIND_LABELS = dict(KINDS)
OBJECT_KINDS = {
    "clients.client": "organization",
    "clients.clientsite": "sites",
    "clients.clientcontact": "contacts",
    "clients.portalaccess": "portal",
}


def _ids(queryset):
    return queryset.annotate(text_id=Cast("pk", CharField())).values("text_id")


def _targets(client, kinds, site):
    """The change history rows of the organization that belong to `kinds`; with `site`, only that
    site's own changes and those of the contacts serving it."""
    targets = Q(pk__in=[])
    if "sites" in kinds:
        sites = ClientSite.objects.filter(client=client)
        if site is not None:
            sites = sites.filter(pk=site.pk)
        targets |= Q(object_type="clients.clientsite", object_id__in=_ids(sites))
    if "contacts" in kinds:
        contacts = ClientContact.objects.filter(client=client)
        if site is not None:
            contacts = contacts.filter(sites=site)
        targets |= Q(object_type="clients.clientcontact", object_id__in=_ids(contacts))
    if site is None and "organization" in kinds:
        targets |= Q(object_type="clients.client", object_id=str(client.pk))
    if site is None and "portal" in kinds:
        targets |= Q(
            object_type="clients.portalaccess",
            object_id__in=_ids(PortalAccess.objects.filter(user__client=client)),
        )
    return targets


def timeline_page(user, client, *, kinds=None, site=None, page=1, per_page=PAGE_SIZE):
    """One page of the organization's timeline for `user` (staff), newest first.

    `kinds` narrows to keys of KINDS (all when empty); `site` narrows to that site's own changes
    and those of the contacts serving it. Returns a Django Page whose object_list holds dicts:
    kind, at and event (core.models.AuditEvent with its actor).
    """
    kinds = set(kinds or KIND_LABELS)
    events = (
        AuditEvent.objects.filter(_targets(client, kinds, site))
        .select_related("actor")
        .order_by("-occurred_at", "-id")
    )
    paginator = Paginator(events, per_page)
    page_obj = paginator.get_page(page)
    page_obj.object_list = [
        {"kind": OBJECT_KINDS.get(event.object_type, ""), "at": event.occurred_at, "event": event}
        for event in page_obj.object_list
    ]
    return page_obj
