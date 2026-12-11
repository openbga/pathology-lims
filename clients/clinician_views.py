"""Staff pages for ordering clinicians and the laboratory's identifier schemes: the Clinicians list,
a clinician's page with their organizations, identifiers and history, the forms that record and
change them, and the Identifier schemes list and forms. Every staff role reads; CLINICIAN_ROLES
change clinicians and SCHEME_ROLES change schemes (clients.clinicians checks again, on the account
as it holds it)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from accounts.roles import require_staff
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lab_profile_views import menu_reading
from core.lists import list_response, return_list_params
from core.models import AuditEvent

from .clinician_forms import (
    AffiliationForm,
    ClinicianEditForm,
    ClinicianFilter,
    ClinicianForm,
    IdentifierForm,
    OrganizationChoiceForm,
    SchemeEditForm,
    SchemeFilter,
    SchemeForm,
    StatusForm,
)
from .clinician_selectors import search_clinicians, with_details
from .clinicians import (
    AFFILIATION_CHANGED,
    CLINICIAN_CHANGED,
    CLINICIAN_FIELDS,
    IDENTIFIER_CHANGED,
    PERSONAL_FIELDS,
    SCHEME_CHANGED,
    DuplicateIdentifier,
    add_affiliation,
    add_identifier,
    create_clinician,
    create_scheme,
    read_confirmation,
    update_affiliation,
    update_clinician,
    update_identifier,
    update_scheme,
)
from .models import (
    Client,
    Clinician,
    ClinicianAffiliation,
    ClinicianIdentifier,
    IdentifierScheme,
    UrgentContact,
)
from .permissions import (
    CLINICIAN_ROLES,
    can_keep_clinicians,
    can_keep_schemes,
    require_clinician_keeper,
    require_scheme_keeper,
)

CLINICIAN_COLUMNS = {
    "name": "family_name",
    "credentials": "credentials",
    "phone": "phone",
    "email": "email",
    "is_active": "is_active",
}
SCHEME_COLUMNS = {"name": "name", "code": "code", "kind": "kind", "is_active": "is_active"}
INACTIVE_CLINICIAN = "This clinician is inactive. Their record and history stay readable."
INACTIVE_IDENTIFIER = (
    "This identifier is inactive. It stays in the clinician's history and is still found by search."
)
INACTIVE_AFFILIATION = "This link has ended. It stays in the clinician's history."
INACTIVE_SCHEME = (
    "This scheme is retired. Identifiers recorded under it keep it; it is not offered for new ones."
)

# A service's field name, as the New clinician form names it.
FORM_FIELDS = {"value": "identifier_value", "scheme": "identifier_scheme"}


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            if name not in form.fields:
                name = FORM_FIELDS.get(name, name)
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _posted_revision(form):
    field = form.fields["expected_revision"]
    try:
        return field.clean(
            field.widget.value_from_datadict(form.data, form.files, "expected_revision")
        )
    except ValidationError:
        return None


def _stale(form, model, pk, message):
    """A form refused by its own checks, on a page drawn before another change to the record:
    say so first (read now, after the form's checks)."""
    current = model.objects.filter(pk=pk).values_list("revision", flat=True).first()
    if _posted_revision(form) not in (None, current):
        form.add_error(None, message)


def _offered(data, exc):
    """The posted data, drawn again with the "save anyway" box: the hidden field carries the
    signed token of what this notice shows (DuplicateIdentifier.confirmation), and the box is
    cleared, so the person confirms what this page shows."""
    data = data.copy()
    data["confirm_duplicates_offered"] = exc.confirmation
    data.pop("confirm_duplicates", None)
    return data


def _confirmation(form):
    """What a posted form sends the service: when the person ticked "save anyway" on a notice
    whose token this application signed, the flag and the token, for the service to compare with
    what holds now under its lock. Otherwise nothing, and a duplicate shows the notice again."""
    token = form.data.get("confirm_duplicates_offered", "")
    if form.cleaned_data.get("confirm_duplicates") and read_confirmation(token) is not None:
        return {"confirm_duplicates": True, "confirmation": token}
    return {}


def _duplicates(exc):
    """The clinicians holding the identifiers a DuplicateIdentifier names, for the page's notice."""
    names = dict(
        IdentifierScheme.objects.filter(
            pk__in=[scheme for scheme, _value in exc.holders]
        ).values_list("pk", "name")
    )
    return [
        {"scheme": names.get(scheme, ""), "value": value, "clinicians": clinicians}
        for (scheme, value), clinicians in exc.holders.items()
    ]


def _preset_client(request):
    """The organization a link came from (?client=<id>): an active one, or None."""
    client_id = whole_number(request.GET.get("client"))
    if client_id is None:
        return None
    return Client.objects.filter(pk=client_id, is_active=True).first()


# --- History ------------------------------------------------------------------------------------

FIELD_LABELS = {
    "family_name": "Family name",
    "given_names": "Given names",
    "credentials": "Credentials",
    "phone": "Phone",
    "fax": "Fax",
    "email": "Email",
    "urgent_contact": "Urgent findings",
    "urgent_contact_note": "Urgent contact note",
    "notes": "Internal notes",
    "is_active": "Active",
}


def _shown(name, value):
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if name == "urgent_contact":
        return UrgentContact(value).label if value in UrgentContact.values else value
    return value


def _clinician_changes(before, after):
    changes = []
    personal = set(after.get("personal_details_changed", ()))
    for field, label in FIELD_LABELS.items():
        if field in PERSONAL_FIELDS:
            if field in personal:
                old = "Not recorded" if not before.get(field) else "Not shown"
                new = "Removed" if not after.get(field) else "Changed"
                changes.append((label, old, new))
        elif field in after and before.get(field) != after.get(field):
            changes.append(
                (label, _shown(field, before.get(field)), _shown(field, after.get(field)))
            )
    return changes


def _entry(event, identifiers, affiliations, clinicians):
    before, after = event.before or {}, event.after or {}
    changes = []
    detail = None
    if event.object_type == "clients.clinicianidentifier":
        identifier = identifiers.get(int(event.object_id))
        what = f"{identifier.scheme.name} {identifier.value}" if identifier else "identifier"
        title = (
            f"Identifier added: {what}"
            if event.action == "clinician_identifier.added"
            else f"Identifier {'reactivated' if after.get('is_active') else 'deactivated'}: {what}"
        )
    elif event.object_type == "clients.clinicianaffiliation":
        affiliation = affiliations.get(int(event.object_id))
        what = str(affiliation) if affiliation else "organization"
        title = (
            f"Organization added: {what}"
            if event.action == "clinician_affiliation.added"
            else f"Organization {'restored' if after.get('is_active') else 'ended'}: {what}"
        )
    else:
        title = {
            "clinician.created": "Clinician recorded",
            "clinician.updated": "Clinician changed",
        }
        title = title.get(event.action, event.action)
        if event.action == "clinician.updated":
            changes = _clinician_changes(before, after)
    if after.get("confirmed_duplicate_of"):
        names = [
            clinicians[pk].display_name if pk in clinicians else f"clinician {pk}"
            for pk in after["confirmed_duplicate_of"]
        ]
        detail = (
            f"Confirmed as a different clinician from {', '.join(names)}, who holds the same "
            "identifier."
        )
    return {
        "title": title,
        "at": event.occurred_at,
        "actor": event.actor,
        "reason": event.reason,
        "changes": changes,
        "detail": detail,
    }


def _clinician_history(clinician, identifiers, affiliations):
    events = list(
        AuditEvent.objects.filter(
            Q(object_type="clients.clinician", object_id=str(clinician.pk))
            | Q(
                object_type="clients.clinicianidentifier",
                object_id__in=[str(identifier.pk) for identifier in identifiers],
            )
            | Q(
                object_type="clients.clinicianaffiliation",
                object_id__in=[str(affiliation.pk) for affiliation in affiliations],
            )
        )
        .select_related("actor")
        .order_by("occurred_at", "pk")
    )
    confirmed = {
        pk for event in events for pk in (event.after or {}).get("confirmed_duplicate_of", ())
    }
    clinicians = Clinician.objects.in_bulk(confirmed)
    by_id = {identifier.pk: identifier for identifier in identifiers}
    links = {affiliation.pk: affiliation for affiliation in affiliations}
    return [_entry(event, by_id, links, clinicians) for event in events]


# --- Clinicians ---------------------------------------------------------------------------------


def _refine(queryset, cleaned):
    queryset = search_clinicians(queryset, cleaned.get("q"))
    if cleaned.get("client"):
        queryset = queryset.filter(
            pk__in=ClinicianAffiliation.objects.filter(
                client=cleaned["client"], is_active=True
            ).values("clinician_id")
        )
    if cleaned.get("scheme"):
        queryset = queryset.filter(
            pk__in=ClinicianIdentifier.objects.filter(
                scheme=cleaned["scheme"], is_active=True
            ).values("clinician_id")
        )
    if cleaned.get("urgent") == "none":
        queryset = queryset.filter(urgent_contact="")
    return queryset


# The list's filters, for the list and for a count of it with the same filters (clients.dashboard).
CLINICIAN_FILTERS = {
    "form_class": ClinicianFilter,
    "search_fields": (),  # search_clinicians, in refine: names and exact identifiers
    "filter_fields": {},
    "refine": _refine,
}


def clinician_rows(user):
    """The clinicians `user` may list: every staff role reads them."""
    require_staff(user)
    return Clinician.objects.all()


@login_required
def clinician_list(request):
    return list_response(
        request,
        queryset=with_details(clinician_rows(request.user)),
        columns=CLINICIAN_COLUMNS,
        default_sort="name",
        template="clients/clinicians/clinician_list.html",
        title="Clinicians",
        placeholder="Name or exact identifier",
        inline=("active", "client"),
        more=("scheme", "urgent"),
        extra={"can_keep_clinicians": can_keep_clinicians(request.user)},
        **CLINICIAN_FILTERS,
    )


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def clinician_detail(request, pk):
    # One reading for the access check and the whole page: facts, identifiers, organizations and
    # history agree.
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        roles = menu_reading(request, reader)
        clinician = get_object_or_404(Clinician.objects.select_related("created_by"), pk=pk)
        identifiers = list(
            clinician.identifiers.select_related("scheme", "created_by").order_by(
                "-is_active", "pk"
            )
        )
        affiliations = list(
            clinician.affiliations.select_related("client", "site").order_by(
                "-is_active", "client__name", "site__name", "pk"
            )
        )
        context = {
            "page_title": clinician.display_name,
            "list_url": reverse(
                "clinicians:list", query=return_list_params(request, ClinicianFilter)
            ),
            "clinician": clinician,
            "identifiers": identifiers,
            "affiliations": affiliations,
            "active_identifiers": sum(1 for identifier in identifiers if identifier.is_active),
            "active_affiliations": sum(1 for link in affiliations if link.is_active),
            "can_keep_clinicians": bool(roles["user_roles"].intersection(CLINICIAN_ROLES)),
            "inactive_notice": INACTIVE_CLINICIAN,
            "history": _clinician_history(clinician, identifiers, affiliations),
            **roles,
        }
    return render(request, "clients/clinicians/clinician_detail.html", context)


@login_required
def clinician_create(request):
    require_clinician_keeper(request.user)
    client = _preset_client(request)
    data = request.POST if request.method == "POST" else None
    duplicates = data is not None and bool(data.get("confirm_duplicates_offered"))
    form = ClinicianForm(data, client=client, duplicates=duplicates)
    holders = []
    if client is not None:
        back = reverse("clients:client-detail", kwargs={"pk": client.pk})
        crumbs = [("Client organizations", reverse("clients:client-list")), (client.name, back)]
    else:
        back = reverse("clinicians:list")
        crumbs = [("Clinicians", back)]
    if request.method == "POST" and form.is_valid():
        client_id, site_id = form.place()
        try:
            clinician = create_clinician(
                actor=request.user,
                client_id=client_id,
                site_id=site_id,
                identifiers=form.identifiers(),
                **_confirmation(form),
                **form.details(),
            )
        except DuplicateIdentifier as exc:
            holders = _duplicates(exc)
            form = ClinicianForm(_offered(data, exc), client=client, duplicates=True)
            form.is_valid()  # cleaned again; the notice above the form says why it waits
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, f"{clinician.display_name} recorded.")
            return redirect("clinicians:detail", pk=clinician.pk)
    return render(
        request,
        "clients/clinicians/clinician_form.html",
        {
            "page_title": "New clinician",
            "submit_label": "Record clinician",
            "form": form,
            "keep": "clinician-new",
            "preset_client": client,
            "crumbs": [*crumbs, ("New clinician", None)],
            "cancel_url": back,
            "holders": holders,
        },
    )


@login_required
def clinician_edit(request, pk):
    require_clinician_keeper(request.user)
    clinician = get_object_or_404(Clinician, pk=pk)
    label = clinician.display_name  # a failed ModelForm validation copies the input onto it
    record_url = reverse("clinicians:detail", kwargs={"pk": clinician.pk})
    data = request.POST if request.method == "POST" else None
    duplicates = data is not None and bool(data.get("confirm_duplicates_offered"))
    initial = {"expected_revision": clinician.revision}
    form = ClinicianEditForm(data, instance=clinician, initial=initial, duplicates=duplicates)
    holders = []
    if request.method == "POST" and form.is_valid():
        try:
            update_clinician(
                actor=request.user,
                clinician_id=clinician.pk,
                expected_revision=form.cleaned_data["expected_revision"],
                reason=form.cleaned_data["reason"],
                **_confirmation(form),
                **{name: form.cleaned_data[name] for name in CLINICIAN_FIELDS},
            )
        except DuplicateIdentifier as exc:
            holders = _duplicates(exc)
            clinician = get_object_or_404(Clinician, pk=pk)
            form = ClinicianEditForm(
                _offered(data, exc), instance=clinician, initial=initial, duplicates=True
            )
            form.is_valid()  # cleaned again; the notice above the form says why it waits
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Changes recorded with their reason.")
            return redirect(record_url)
    elif form.is_bound:
        _stale(form, Clinician, clinician.pk, CLINICIAN_CHANGED)
    return render(
        request,
        "clients/clinicians/clinician_form.html",
        {
            "page_title": f"Edit {label}",
            "submit_label": "Save changes",
            "form": form,
            "object": clinician,
            "inactive_notice": INACTIVE_CLINICIAN,
            "crumbs": [
                ("Clinicians", reverse("clinicians:list")),
                (label, record_url),
                ("Edit", None),
            ],
            "cancel_url": record_url,
            "holders": holders,
        },
    )


# --- Identifiers --------------------------------------------------------------------------------


@login_required
def identifier_add(request, pk):
    require_clinician_keeper(request.user)
    clinician = get_object_or_404(Clinician, pk=pk)
    record_url = reverse("clinicians:detail", kwargs={"pk": clinician.pk})
    data = request.POST if request.method == "POST" else None
    duplicates = data is not None and bool(data.get("confirm_duplicates_offered"))
    form = IdentifierForm(data, duplicates=duplicates)
    holders = []
    if request.method == "POST" and form.is_valid():
        try:
            add_identifier(
                actor=request.user,
                clinician_id=clinician.pk,
                scheme=form.cleaned_data["scheme"],
                value=form.cleaned_data["value"],
                **_confirmation(form),
            )
        except DuplicateIdentifier as exc:
            clinician = exc.clinician
            holders = _duplicates(exc)
            form = IdentifierForm(_offered(data, exc), duplicates=True)
            form.is_valid()  # cleaned again; the notice above the form says why it waits
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Identifier added.")
            return redirect(record_url)
    return render(
        request,
        "clients/clinicians/identifier_form.html",
        {
            "page_title": "Add identifier",
            "submit_label": "Add identifier",
            "form": form,
            "clinician": clinician,
            "clinician_inactive": not clinician.is_active,
            "crumbs": [
                ("Clinicians", reverse("clinicians:list")),
                (clinician.display_name, record_url),
                ("Add identifier", None),
            ],
            "cancel_url": record_url,
            "holders": holders,
        },
    )


@login_required
def identifier_edit(request, pk, identifier_pk):
    require_clinician_keeper(request.user)
    clinician = get_object_or_404(Clinician, pk=pk)
    identifier = (
        ClinicianIdentifier.objects.select_related("scheme")
        .filter(pk=identifier_pk, clinician=clinician)
        .first()
    )
    if identifier is None:
        raise Http404("No such identifier of this clinician.")
    record_url = reverse("clinicians:detail", kwargs={"pk": clinician.pk})
    data = request.POST if request.method == "POST" else None
    duplicates = data is not None and bool(data.get("confirm_duplicates_offered"))
    initial = {"is_active": identifier.is_active, "expected_revision": identifier.revision}
    status_help = (
        "Clear to deactivate an identifier written wrongly or no longer used. Add the right one "
        "on the clinician's page."
    )
    form = StatusForm(data, initial=initial, duplicates=duplicates, status_help=status_help)
    holders = []
    if request.method == "POST" and form.is_valid():
        try:
            update_identifier(
                actor=request.user,
                identifier_id=identifier.pk,
                expected_revision=form.cleaned_data["expected_revision"],
                reason=form.cleaned_data["reason"],
                is_active=form.cleaned_data["is_active"],
                **_confirmation(form),
            )
        except DuplicateIdentifier as exc:
            clinician = exc.clinician
            holders = _duplicates(exc)
            form = StatusForm(
                _offered(data, exc), initial=initial, duplicates=True, status_help=status_help
            )
            form.is_valid()  # cleaned again; the notice above the form says why it waits
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Changes recorded with their reason.")
            return redirect(record_url)
    elif form.is_bound:
        _stale(form, ClinicianIdentifier, identifier.pk, IDENTIFIER_CHANGED)
    title = f"{identifier.scheme.name} {identifier.value}"
    events = AuditEvent.objects.filter(
        object_type="clients.clinicianidentifier", object_id=str(identifier.pk)
    )
    return render(
        request,
        "clients/clinicians/identifier_form.html",
        {
            "page_title": f"Edit {title}",
            "submit_label": "Save changes",
            "form": form,
            "clinician": clinician,
            "identifier": identifier,
            "object": identifier,
            "inactive_notice": INACTIVE_IDENTIFIER,
            "crumbs": [
                ("Clinicians", reverse("clinicians:list")),
                (clinician.display_name, record_url),
                (title, None),
            ],
            "cancel_url": record_url,
            "holders": holders,
            "history": list(events.select_related("actor").order_by("-occurred_at")),
        },
    )


# --- Organizations ------------------------------------------------------------------------------


@login_required
def affiliation_add(request, pk):
    require_clinician_keeper(request.user)
    clinician = get_object_or_404(Clinician, pk=pk)
    record_url = reverse("clinicians:detail", kwargs={"pk": clinician.pk})
    crumbs = [
        ("Clinicians", reverse("clinicians:list")),
        (clinician.display_name, record_url),
        ("Add organization", None),
    ]
    client = _preset_client(request)
    if client is None:
        # First step: choose the organization (sent with GET, so the next step offers its sites).
        choice = OrganizationChoiceForm(request.GET if "client" in request.GET else None)
        if choice.is_bound:
            choice.is_valid()
        return render(
            request,
            "clients/clinicians/affiliation_form.html",
            {
                "page_title": "Add organization",
                "choice": choice,
                "clinician": clinician,
                "clinician_inactive": not clinician.is_active,
                "crumbs": crumbs,
                "cancel_url": record_url,
            },
        )
    form = AffiliationForm(request.POST if request.method == "POST" else None, client=client)
    if request.method == "POST" and form.is_valid():
        site = form.cleaned_data.get("site")
        try:
            add_affiliation(
                actor=request.user,
                clinician_id=clinician.pk,
                client_id=client.pk,
                site_id=site.pk if site else None,
            )
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, f"{client.name} added.")
            return redirect(record_url)
    return render(
        request,
        "clients/clinicians/affiliation_form.html",
        {
            "page_title": "Add organization",
            "submit_label": "Add organization",
            "form": form,
            "client": client,
            "clinician": clinician,
            "clinician_inactive": not clinician.is_active,
            "crumbs": crumbs,
            "cancel_url": record_url,
            "change_url": reverse("clinicians:affiliation-add", kwargs={"pk": clinician.pk}),
        },
    )


@login_required
def affiliation_edit(request, pk, affiliation_pk):
    require_clinician_keeper(request.user)
    clinician = get_object_or_404(Clinician, pk=pk)
    affiliation = (
        ClinicianAffiliation.objects.select_related("client", "site")
        .filter(pk=affiliation_pk, clinician=clinician)
        .first()
    )
    if affiliation is None:
        raise Http404("No such organization of this clinician.")
    record_url = reverse("clinicians:detail", kwargs={"pk": clinician.pk})
    initial = {"is_active": affiliation.is_active, "expected_revision": affiliation.revision}
    form = StatusForm(
        request.POST if request.method == "POST" else None,
        initial=initial,
        status_help="Clear when the clinician no longer works here. Tick to restore the link.",
    )
    if request.method == "POST" and form.is_valid():
        try:
            update_affiliation(
                actor=request.user,
                affiliation_id=affiliation.pk,
                expected_revision=form.cleaned_data["expected_revision"],
                reason=form.cleaned_data["reason"],
                is_active=form.cleaned_data["is_active"],
            )
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Changes recorded with their reason.")
            return redirect(record_url)
    elif form.is_bound:
        _stale(form, ClinicianAffiliation, affiliation.pk, AFFILIATION_CHANGED)
    title = str(affiliation)
    events = AuditEvent.objects.filter(
        object_type="clients.clinicianaffiliation", object_id=str(affiliation.pk)
    )
    return render(
        request,
        "clients/clinicians/affiliation_status_form.html",
        {
            "page_title": f"Edit {title}",
            "submit_label": "Save changes",
            "form": form,
            "clinician": clinician,
            "affiliation": affiliation,
            "object": affiliation,
            "inactive_notice": INACTIVE_AFFILIATION,
            "crumbs": [
                ("Clinicians", reverse("clinicians:list")),
                (clinician.display_name, record_url),
                (title, None),
            ],
            "cancel_url": record_url,
            "history": list(events.select_related("actor").order_by("-occurred_at")),
        },
    )


# --- Identifier schemes -------------------------------------------------------------------------


@login_required
def scheme_list(request):
    require_staff(request.user)
    return list_response(
        request,
        queryset=IdentifierScheme.objects.all(),
        columns=SCHEME_COLUMNS,
        default_sort="name",
        form_class=SchemeFilter,
        search_fields=("name", "code", "description"),
        filter_fields={"kind": "kind"},
        template="clients/clinicians/scheme_list.html",
        title="Identifier schemes",
        placeholder="Name, code or description",
        inline=("active", "kind"),
        extra={"can_keep_schemes": can_keep_schemes(request.user)},
    )


@login_required
def scheme_create(request):
    require_scheme_keeper(request.user)
    form = SchemeForm(request.POST if request.method == "POST" else None)
    list_url = reverse("clinicians:scheme-list")
    if request.method == "POST" and form.is_valid():
        try:
            scheme = create_scheme(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, f"{scheme.name} added.")
            return redirect(list_url)
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": "New identifier scheme",
            "submit_label": "Add scheme",
            "form": form,
            "crumbs": [("Identifier schemes", list_url), ("New scheme", None)],
            "cancel_url": list_url,
        },
    )


@login_required
def scheme_edit(request, pk):
    require_scheme_keeper(request.user)
    scheme = get_object_or_404(IdentifierScheme, pk=pk)
    name = scheme.name  # a failed ModelForm validation copies the input onto the instance
    list_url = reverse("clinicians:scheme-list")
    form = SchemeEditForm(
        request.POST if request.method == "POST" else None,
        instance=scheme,
        initial={"expected_revision": scheme.revision},
    )
    if request.method == "POST" and form.is_valid():
        data = dict(form.cleaned_data)
        try:
            update_scheme(
                actor=request.user,
                scheme_id=scheme.pk,
                expected_revision=data.pop("expected_revision"),
                reason=data.pop("reason"),
                **data,
            )
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, "Changes recorded with their reason.")
            return redirect(list_url)
    elif form.is_bound:
        _stale(form, IdentifierScheme, scheme.pk, SCHEME_CHANGED)
    return render(
        request,
        "clients/clinicians/scheme_form.html",
        {
            "page_title": f"Edit {name}",
            "submit_label": "Save changes",
            "form": form,
            "object": scheme,
            "code": scheme.code,
            "kind": scheme.get_kind_display(),
            "inactive_notice": INACTIVE_SCHEME,
            "crumbs": [("Identifier schemes", list_url), (name, None)],
            "cancel_url": list_url,
            "history": list(
                AuditEvent.objects.filter(
                    object_type="clients.identifierscheme", object_id=str(scheme.pk)
                )
                .select_related("actor")
                .order_by("-occurred_at")
            ),
        },
    )
