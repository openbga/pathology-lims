"""Staff pages for client organizations: the list, the record page, and create/edit forms for
organizations and their contacts. Every staff role reads; MANAGE_ROLES change (clients.services
checks again)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from accounts.grant_ends import has_ended, last_day_of
from accounts.models import User
from accounts.roles import require_staff
from core.grids import active_filters
from core.lists import list_response, return_list_params, toolbar_context
from core.models import AuditEvent

from .clinician_selectors import client_clinicians
from .forms import (
    ClientEditForm,
    ClientFilter,
    ClientForm,
    ContactEditForm,
    ContactForm,
    PortalAccessForm,
    SiteEditForm,
    SiteForm,
    TimelineFilter,
)
from .models import Client, ClientContact, ClientSite, PortalAccess
from .permissions import can_keep_clinicians, require_client_manager
from .services import (
    CHANGED,
    UNSHOWN,
    add_contact,
    clinician_sites,
    create_client,
    create_site,
    set_portal_access,
    update_client,
    update_contact,
    update_site,
)
from .timeline import timeline_page

CLIENT_COLUMNS = {
    name: name
    for name in (
        "name",
        "account_number",
        "organization_type",
        "email",
        "phone",
        "city",
        "region",
        "is_active",
    )
}
INACTIVE_NOTICE = "This organization is inactive. Its records and history stay readable."
RECENT = 8
CLINICIANS_SHOWN = 10  # on the organization's page; the Clinicians list shows them all


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _history(model_label, pk, limit=None):
    events = (
        AuditEvent.objects.filter(object_type=model_label, object_id=str(pk))
        .select_related("actor")
        .order_by("-occurred_at")
    )
    return events[:limit] if limit else events


def _refine(queryset, cleaned):
    if cleaned.get("contacts") == "none":
        queryset = queryset.exclude(contacts__is_active=True)
    return queryset


# The list's filters, for the list and for a count of it with the same filters (clients.dashboard).
LIST_FILTERS = {
    "form_class": ClientFilter,
    "search_fields": ("name", "account_number", "specialty", "email", "phone", "city", "region"),
    "filter_fields": {"region": "region__iexact", "organization_type": "organization_type"},
    "refine": _refine,
}


def client_rows(user):
    """The organizations `user` may list: every staff role reads them."""
    require_staff(user)
    return Client.objects.select_related("parent")


@login_required
def client_list(request):
    return list_response(
        request,
        queryset=client_rows(request.user),
        columns=CLIENT_COLUMNS,
        default_sort="name",
        template="clients/client_list.html",
        title="Client organizations",
        placeholder="Organization, account code, specialty, email, phone or place",
        inline=("active",),
        more=("organization_type", "region", "contacts"),
        **LIST_FILTERS,
    )


@login_required
def client_create(request):
    require_client_manager(request.user)
    # Bound for every POST, an empty one included, so it says what is missing.
    form = ClientForm(request.POST if request.method == "POST" else None)
    list_url = reverse("clients:client-list")
    if request.method == "POST" and form.is_valid():
        try:
            client = create_client(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, f"{client.name} added.")
            return redirect("clients:client-detail", pk=client.pk)
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": "New client organization",
            "submit_label": "Create organization",
            "form": form,
            # What was typed is kept when a session limit signs the person out (accounts.kept).
            "keep": "client-new",
            "crumbs": [("Client organizations", list_url), ("New organization", None)],
            "cancel_url": list_url,
        },
    )


@login_required
def client_edit(request, pk):
    require_client_manager(request.user)
    client = get_object_or_404(Client, pk=pk)
    name = client.name  # a failed ModelForm validation copies the input onto the instance
    record_url = reverse("clients:client-detail", kwargs={"pk": client.pk})
    form = ClientEditForm(
        request.POST if request.method == "POST" else None,
        instance=client,
        initial={"expected_revision": client.revision},
    )
    if request.method == "POST" and form.is_valid():
        try:
            update_client(actor=request.user, client_id=client.pk, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Changes recorded with their reason.")
            return redirect(record_url)
    elif form.is_bound and _posted_revision(form) not in (
        None,
        Client.objects.filter(pk=client.pk).values_list("revision", flat=True).first(),
    ):
        # Refused by the form itself (a choice no longer offered, such as an owner replaced and
        # deactivated meanwhile), on a page drawn before another change (read now, after the
        # form's checks): say so first.
        form.add_error(None, CHANGED)
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": f"Edit {name}",
            "submit_label": "Save changes",
            "form": form,
            "object": client,
            "inactive_notice": INACTIVE_NOTICE,
            "crumbs": [
                ("Client organizations", reverse("clients:client-list")),
                (name, record_url),
                ("Edit", None),
            ],
            "cancel_url": record_url,
        },
    )


def _posted_revision(form):
    """The revision a posted form was drawn with, read as the form's own field reads it; None
    when it is missing or unreadable (then nothing says another person changed the record)."""
    field = form.fields["expected_revision"]
    try:
        return field.clean(
            field.widget.value_from_datadict(form.data, form.files, "expected_revision")
        )
    except ValidationError:
        return None


def _portal_accounts(client):
    """Portal accounts of the organization, each with `current_access`: its PortalAccess when
    granted for this organization, else None (not set, or left from another organization). An
    access carries `last_day` (its end as a day, or None) and `ended` (its end has passed by the
    database's clock, read in the same statement: accounts.grant_ends)."""
    accounts = list(
        User.objects.filter(client=client)
        .select_related("portal_access__contact", "portal_access__ordering_clinician")
        .prefetch_related("portal_access__sites")
        .annotate(access_ended=has_ended("portal_access__ends_at"))
        .order_by("-is_active", "email")
    )
    for account in accounts:
        access = getattr(account, "portal_access", None)
        account.current_access = access if access and access.applies_to(account) else None
        if account.current_access is not None:
            access.last_day = last_day_of(access.ends_at)
            access.ended = account.access_ended
    _mark_ordering(client, [a.current_access for a in accounts if a.current_access is not None])
    return accounts


def _mark_ordering(client, grants):
    """Set `can_order` on each access that names a clinician: whether its account may order
    somewhere now, by the rule of portal_orders.rights, read once for the page."""
    grants = [access for access in grants if access.ordering_clinician_id is not None]
    if not grants:
        return
    places = clinician_sites(client.pk, {access.ordering_clinician_id for access in grants})
    active = set(client.sites.filter(is_active=True).values_list("pk", flat=True))
    for access in grants:
        works_at = places.get(access.ordering_clinician_id, set())
        seen = active if access.whole_organization else active & {s.pk for s in access.sites.all()}
        access.can_order = client.is_active and (
            bool(seen if None in works_at else seen & works_at)
            or (None in works_at and access.whole_organization)
        )


def _toc(**counts):
    """On-this-page anchors of the organization page, in page order, with counts."""
    items = [("organization-heading", "Organization")]
    for anchor, label, count in (
        ("sites-heading", "Sites", counts["sites"]),
        ("contacts-heading", "Contacts", counts["contacts"]),
        ("clinicians-heading", "Clinicians", counts["clinicians"]),
        ("portal-heading", "Portal accounts", counts["portal"]),
    ):
        items.append((anchor, f"{label} ({count})"))
    items.append(("history-heading", "History"))
    return items


@login_required
def client_detail(request, pk):
    require_staff(request.user)
    client = get_object_or_404(Client.objects.select_related("parent", "account_owner"), pk=pk)
    contacts = list(client.contacts.prefetch_related("sites"))
    portal_users = list(_portal_accounts(client))
    sites = list(client.sites.order_by("-is_active", "name", "pk"))
    # The clinicians who work at the organization or its sites (clients.clinician_selectors): the
    # first few links on this page, all of them in the Clinicians list filtered to it.
    links = client_clinicians(client)
    clinician_count = (
        links.filter(is_active=True, clinician__is_active=True)
        .order_by()
        .values("clinician_id")
        .distinct()
        .count()
    )
    return render(
        request,
        "clients/client_detail.html",
        {
            "page_title": client.name,
            "list_url": reverse(
                "clients:client-list", query=return_list_params(request, ClientFilter)
            ),
            "client": client,
            "children": client.children.order_by("-is_active", "name"),
            "contacts": contacts,
            "sites": sites,
            "portal_users": portal_users,
            "clinician_links": list(links[:CLINICIANS_SHOWN]),
            "clinician_count": clinician_count,
            "can_keep_clinicians": can_keep_clinicians(request.user) and client.is_active,
            "can_invite": request.user.is_active and request.user.is_superuser,
            "inactive_notice": INACTIVE_NOTICE,
            "history": _history("clients.client", client.pk, RECENT),
            "toc": _toc(
                sites=len(sites),
                contacts=len(contacts),
                clinicians=clinician_count,
                portal=len(portal_users),
            ),
        },
    )


@login_required
def portal_access_edit(request, pk, user_pk):
    require_client_manager(request.user)
    client = get_object_or_404(Client, pk=pk)
    account = get_object_or_404(User, pk=user_pk, client=client)
    stored = (
        PortalAccess.objects.filter(user=account)
        .select_related("contact")
        .annotate(ended=has_ended())
        .first()
    )
    # Access granted for another organization (the account was moved) shows as not set; saving
    # replaces it, with a reason because a record exists.
    access = stored if stored and stored.applies_to(account) else None
    granted = bool(access and (access.whole_organization or access.sites.exists()))
    initial = {
        "contact": access.contact_id if access else None,
        "scope": "sites"
        if access and not access.whole_organization and granted
        else "organization",
        "last_day": last_day_of(access.ends_at) if access else None,
        "ordering_clinician": access.ordering_clinician_id if access else None,
        "shown_last_day": last_day_of(access.ends_at) if access else None,
        "expected_revision": stored.revision if stored else 0,
    }
    data = request.POST if request.method == "POST" else None
    # A page that sent back no shown day is read as showing the stored end's day as the service
    # holds it (UNSHOWN), not as read here.
    unshown = data is not None and "shown_last_day" not in data
    if unshown:
        # Drawn again (after a refusal) with the stored end's day as read here.
        data = data.copy()
        shown = initial["shown_last_day"]
        data["shown_last_day"] = shown.isoformat() if shown else ""
    form = PortalAccessForm(data, account=account, access=stored, initial=initial)
    record_url = reverse("clients:client-detail", kwargs={"pk": client.pk})
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            set_portal_access(
                actor=request.user,
                user_id=account.pk,
                contact=data["contact"],
                whole_organization=data["whole_organization"],
                sites=data.get("sites") or (),
                last_day=data.get("last_day"),
                ordering_clinician=data.get("ordering_clinician"),
                # As the page showed it.
                shown_last_day=UNSHOWN if unshown else data.get("shown_last_day"),
                expected_client_id=client.pk,  # the organization this form was decided for
                expected_revision=data.get("expected_revision"),
                reason=data.get("reason", ""),
            )
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Portal access saved.")
            return redirect(record_url)
    name = account.get_full_name() or account.get_username()
    return render(
        request,
        "clients/portal_access_form.html",
        {
            "page_title": f"Portal access of {name}",
            "client": client,
            "account": account,
            "access": access,
            "granted": granted,
            "form": form,
            "cancel_url": record_url,
            "history": _history("clients.portalaccess", stored.pk) if stored else [],
        },
    )


@login_required
def contact_edit(request, pk, contact_pk=None):
    require_client_manager(request.user)
    client = get_object_or_404(Client, pk=pk)
    contact = get_object_or_404(ClientContact, pk=contact_pk, client=client) if contact_pk else None
    if contact:
        form = ContactEditForm(
            request.POST or None,
            instance=contact,
            client=client,
            initial={"expected_revision": contact.revision},
        )
    else:
        form = ContactForm(request.POST or None, client=client)
    if request.method == "POST" and form.is_valid():
        try:
            if contact:
                update_contact(actor=request.user, contact_id=contact.pk, **form.cleaned_data)
            else:
                add_contact(actor=request.user, client_id=client.pk, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Contact saved.")
            return redirect("clients:client-detail", pk=client.pk)
    return render(
        request,
        "clients/contact_form.html",
        {
            "page_title": f"Edit {contact.name}" if contact else "Add contact",
            "client": client,
            "form": form,
            "contact": contact,
            "history": _history("clients.clientcontact", contact.pk) if contact else [],
        },
    )


@login_required
def site_edit(request, pk, site_pk=None):
    require_client_manager(request.user)
    client = get_object_or_404(Client, pk=pk)
    site = get_object_or_404(ClientSite, pk=site_pk, client=client) if site_pk else None
    record_url = reverse("clients:client-detail", kwargs={"pk": client.pk})
    if site:
        name = site.name
        form = SiteEditForm(
            request.POST or None, instance=site, initial={"expected_revision": site.revision}
        )
    else:
        form = SiteForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            if site:
                update_site(actor=request.user, site_id=site.pk, **form.cleaned_data)
            else:
                create_site(actor=request.user, client_id=client.pk, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Site saved.")
            return redirect(record_url)
    return render(
        request,
        "clients/site_form.html",
        {
            "page_title": f"Edit {name}" if site else "Add site",
            "submit_label": "Save changes" if site else "Add site",
            "form": form,
            "object": site,
            "inactive_notice": "This site is inactive. Its records and history are kept.",
            "crumbs": [
                ("Client organizations", reverse("clients:client-list")),
                (client.name, record_url),
                (f"Edit {name}" if site else "Add site", None),
            ],
            "cancel_url": record_url,
            "history": _history("clients.clientsite", site.pk) if site else [],
        },
    )


@login_required
def client_timeline(request, pk):
    require_staff(request.user)
    client = get_object_or_404(Client, pk=pk)
    form = TimelineFilter(request.GET, client=client)
    valid = form.is_valid()
    kind = form.cleaned_data["kind"] if valid else ""
    site = form.cleaned_data["site"] if valid else None
    page_obj = timeline_page(
        request.user,
        client,
        kinds=[kind] if kind else None,
        site=site,
        page=request.GET.get("page"),
    )
    if not valid:
        page_obj.object_list = []
    chips = active_filters(request, form) if valid else []
    record_url = reverse("clients:client-detail", kwargs={"pk": client.pk})
    return render(
        request,
        "clients/client_timeline.html",
        {
            "page_title": f"Timeline of {client.name}",
            "client": client,
            "filter_form": form,
            "active_filters": chips,
            **toolbar_context(form, chips, inline=("kind", "site")),
            "page_obj": page_obj,
            "record_url": record_url,
        },
    )
