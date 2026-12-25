"""Staff pages for the laboratory's reference lists (case types, procedures, fixatives, priorities
and sex values): a list under the Reference data tabs, a record page with its history, and the
forms that add and change each. Every staff role reads; KEEPER_ROLES change (catalog.services
checks again, on the account as it holds it). The kinds share these views through a Kind, which
names each one's model, forms, services, columns and wording."""

from contextlib import nullcontext
from dataclasses import dataclass, field
from functools import partial

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from accounts.roles import require_staff
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response, return_list_params
from core.models import AuditEvent
from reports import remote_sites
from reports.models import AmendmentCategory, RemoteSite
from requisitions.models import DeficiencyReason

from . import forms, services
from .models import (
    MARKER_FIELDS,
    MARKER_KINDS,
    CaseKind,
    CaseType,
    Fixative,
    MarkerChoice,
    MarkerPanel,
    Priority,
    Procedure,
    SexValue,
    Stain,
    StainKind,
)
from .permissions import KEEPER_ROLES, can_keep_catalog, require_catalog_keeper
from .revisions import frozen
from .selectors import (
    current_marker_panel,
    marker_panel_members,
    offered_marker_panels,
    offered_marker_stains,
)

SECTION = "Reference data"
CONTENTION = {"40P01", "40001"}  # deadlock_detected, serialization_failure


@dataclass(frozen=True)
class Kind:
    model: type
    noun: str  # "case type"
    title: str  # the tab's label and the list's document title: "Case types"
    route: str  # URL name prefix: "catalog:case-type"
    template: str  # list template
    form: type
    edit_form: type
    filter: type
    create: object
    update: object
    id_name: str  # the update service's keyword for the record's id
    columns: dict
    default_sort: str
    search_fields: tuple
    placeholder: str
    labels: dict  # field: label, for the facts and the history's changes, in the order shown
    filter_fields: dict = field(default_factory=dict)
    inline: tuple = ("active",)
    empty_body: str = ""
    section: str = SECTION
    choices: type | None = None  # the TextChoices of the record's `kind`, if it has one
    keepers_only: bool = False  # only those who keep the list read it
    present: object = None  # list_response's `present`, for what the list shows beside a record
    grid: str | None = None  # the list's name in saved column choices, where the template asks
    related: object = None  # called with (record, reader keeps the list): more for its page
    facts: object = None  # called with the record: its (label, value) pairs, instead of `labels`
    history: object = None  # called with the record: its history entries, instead of `_history`

    @property
    def object_type(self):
        return self.model._meta.label_lower

    @property
    def changed(self):
        return services.CHANGED[self.model]

    @property
    def retired(self):
        return (
            f"This {self.noun} is retired. It stays on the records that use it and is not "
            "offered for new ones."
        )


CASE_TYPES = Kind(
    model=CaseType,
    noun="case type",
    title="Case types",
    route="catalog:case-type",
    template="catalog/case_type_list.html",
    form=forms.CaseTypeForm,
    edit_form=forms.CaseTypeEditForm,
    filter=forms.CaseTypeFilter,
    create=services.create_case_type,
    update=services.update_case_type,
    id_name="case_type_id",
    columns={
        "name": "name",
        "code": "code",
        "kind": "kind",
        "prefix": "prefix",
        "is_active": "is_active",
    },
    default_sort="name",
    search_fields=("name", "code", "prefix"),
    placeholder="Name, code or prefix",
    labels={
        "name": "Name",
        "kind": "Kind",
        "prefix": "Case number prefix",
        "is_active": "Active",
    },
    filter_fields={"kind": "kind"},
    inline=("active", "kind"),
    choices=CaseKind,
    empty_body="Add the kinds of case the laboratory accessions, such as surgical pathology or "
    "non-gynecologic cytology. Each gives its case numbers their prefix.",
)
PROCEDURES = Kind(
    model=Procedure,
    noun="procedure",
    title="Procedures",
    route="catalog:procedure",
    template="catalog/procedure_list.html",
    form=forms.ProcedureForm,
    edit_form=forms.ProcedureEditForm,
    filter=forms.StatusFilter,
    create=services.create_procedure,
    update=services.update_procedure,
    id_name="procedure_id",
    columns={"name": "name", "code": "code", "is_active": "is_active"},
    default_sort="name",
    search_fields=("name", "code"),
    placeholder="Name or code",
    labels={"name": "Name", "is_active": "Active"},
    empty_body="Add the procedures specimens are obtained by, such as a punch biopsy or an "
    "excision.",
)
FIXATIVES = Kind(
    model=Fixative,
    noun="fixative",
    title="Fixatives",
    route="catalog:fixative",
    template="catalog/fixative_list.html",
    form=forms.FixativeForm,
    edit_form=forms.FixativeEditForm,
    filter=forms.StatusFilter,
    create=services.create_fixative,
    update=services.update_fixative,
    id_name="fixative_id",
    columns={"name": "name", "code": "code", "is_active": "is_active"},
    default_sort="name",
    search_fields=("name", "code"),
    placeholder="Name or code",
    labels={"name": "Name", "is_active": "Active"},
    empty_body="Add what specimens arrive in, such as 10% neutral buffered formalin.",
)
DEFICIENCY_REASONS = Kind(
    model=DeficiencyReason,
    noun="deficiency reason",
    title="Deficiency reasons",
    route="catalog:deficiency-reason",
    template="catalog/deficiency_reason_list.html",
    form=forms.DeficiencyReasonForm,
    edit_form=forms.DeficiencyReasonEditForm,
    filter=forms.StatusFilter,
    create=services.create_reason,
    update=services.update_reason,
    id_name="reason_id",
    columns={"name": "name", "code": "code", "is_active": "is_active"},
    default_sort="name",
    search_fields=("name", "code"),
    placeholder="Name or code",
    labels={"name": "Name", "is_active": "Active"},
    empty_body="Add the reasons your laboratory records, such as a leaking container.",
    section="Setup",
)
AMENDMENT_CATEGORIES = Kind(
    model=AmendmentCategory,
    noun="amendment category",
    title="Amendment categories",
    route="catalog:amendment-category",
    template="catalog/amendment_category_list.html",
    form=forms.AmendmentCategoryForm,
    edit_form=forms.AmendmentCategoryEditForm,
    filter=forms.StatusFilter,
    create=services.create_amendment_category,
    update=services.update_amendment_category,
    id_name="category_id",
    columns={"name": "name", "code": "code", "is_active": "is_active"},
    default_sort="name",
    search_fields=("name", "code"),
    placeholder="Name or code",
    labels={"name": "Name", "is_active": "Active"},
    empty_body="Add the categories pathologists can choose when amending reports.",
    section="Setup",
)


def _with_users(rows):
    """Each remote site of a list page with who signed from it (reports.remote_sites.users)."""
    rows = list(rows)
    users = remote_sites.users([row.pk for row in rows])
    for row in rows:
        row.users = users[row.pk]
    return rows


REMOTE_SITES = Kind(
    model=RemoteSite,
    noun="remote site",
    title="Remote sites",
    route="catalog:remote-site",
    template="catalog/remote_site_list.html",
    form=forms.RemoteSiteForm,
    edit_form=forms.RemoteSiteEditForm,
    filter=forms.StatusFilter,
    create=services.create_remote_site,
    update=services.update_remote_site,
    id_name="site_id",
    columns={"code": "code", "name": "name", "is_active": "is_active"},
    default_sort="code",
    search_fields=("code", "name", "location"),
    placeholder="Code, name or location",
    labels={"name": "Name", "location": "Location", "is_active": "Active"},
    empty_body="Add the places away from the laboratory where people review digital images and "
    "data before they sign a report. Reports print the site's code.",
    section="Setup",
    keepers_only=True,
    present=_with_users,
)
PRIORITIES = Kind(
    model=Priority,
    noun="priority",
    title="Priorities",
    route="catalog:priority",
    template="catalog/priority_list.html",
    form=forms.PriorityForm,
    edit_form=forms.PriorityEditForm,
    filter=forms.StatusFilter,
    create=services.create_priority,
    update=services.update_priority,
    id_name="priority_id",
    columns={
        "position": "position",
        "name": "name",
        "code": "code",
        "is_default": "is_default",
        "is_active": "is_active",
    },
    default_sort="position",
    search_fields=("name", "code"),
    placeholder="Name or code",
    labels={
        "name": "Name",
        "position": "Order",
        "is_default": "Default for new cases",
        "is_active": "Active",
    },
    empty_body="Add how urgently cases are worked, such as routine, rush and STAT, and mark "
    "one as the default.",
)
SEX_VALUES = Kind(
    model=SexValue,
    noun="sex value",
    title="Sex values",
    route="catalog:sex-value",
    template="catalog/sex_value_list.html",
    form=forms.SexValueForm,
    edit_form=forms.SexValueEditForm,
    filter=forms.StatusFilter,
    create=services.create_sex_value,
    update=services.update_sex_value,
    id_name="sex_value_id",
    columns={
        "position": "position",
        "name": "name",
        "code": "code",
        "means_unknown": "means_unknown",
        "is_active": "is_active",
    },
    default_sort="position",
    search_fields=("name", "code"),
    placeholder="Name or code",
    labels={
        "name": "Name",
        "position": "Order",
        "means_unknown": "Means unknown",
        "is_active": "Active",
    },
    empty_body="Add the values a patient's sex is recorded with, and mark the one that means "
    "unknown.",
)
STAINS = Kind(
    model=Stain,
    noun="stain",
    title="Stains",
    route="catalog:stain",
    template="catalog/stain_list.html",
    form=forms.StainForm,
    edit_form=forms.StainEditForm,
    filter=forms.StainFilter,
    create=services.create_stain,
    update=services.update_stain,
    id_name="stain_id",
    columns={
        "name": "name",
        "code": "code",
        "kind": "kind",
        "needs_control": "needs_control",
        "is_default": "is_default",
        "is_active": "is_active",
    },
    default_sort="name",
    search_fields=("name", "code"),
    placeholder="Name or code",
    labels={
        "name": "Name",
        "kind": "Kind",
        "needs_control": "Needs a control slide",
        "note": "Note for staff",
        "clone": "Clone",
        "supplier": "Supplier",
        "protocol_note": "Protocol note",
        "is_default": "Default for new blocks",
        "is_active": "Active",
    },
    filter_fields={"kind": "kind"},
    inline=("active", "kind"),
    choices=StainKind,
    empty_body="Add the stains and procedures the laboratory performs, such as hematoxylin and "
    "eosin, special stains and immunohistochemistry, and mark the routine stain as the default "
    "for new blocks.",
)
MARKER_CHOICES = Kind(
    model=MarkerChoice,
    noun="marker result choice",
    title="Marker result choices",
    route="catalog:marker-choice",
    template="catalog/marker_list.html",
    form=forms.MarkerChoiceForm,
    edit_form=forms.MarkerChoiceEditForm,
    filter=forms.StatusFilter,
    create=services.create_marker_choice,
    update=services.update_marker_choice,
    id_name="choice_id",
    columns={"name": "name", "code": "code", "position": "position", "is_active": "is_active"},
    default_sort="position",
    search_fields=("name", "code"),
    placeholder="Name or code",
    labels={"name": "Name", "position": "Order", "is_active": "Active"},
    empty_body="Add the wording your laboratory offers when staff record marker results.",
)
MARKER_PANELS = Kind(
    model=MarkerPanel,
    noun="marker panel",
    title="Marker panels",
    route="catalog:marker-panel",
    template="catalog/marker_list.html",
    form=forms.MarkerPanelForm,
    edit_form=forms.MarkerPanelEditForm,
    filter=forms.StatusFilter,
    create=services.create_marker_panel,
    update=services.update_marker_panel,
    id_name="panel_id",
    columns={"name": "name", "code": "code", "is_active": "is_active"},
    default_sort="name",
    search_fields=("name", "code"),
    placeholder="Name or code",
    labels={"name": "Name", "is_active": "Active"},
    empty_body="Add ordered groups of IHC and ISH stains the laboratory requests together.",
)
KINDS = (CASE_TYPES, PROCEDURES, FIXATIVES, PRIORITIES, SEX_VALUES, STAINS)


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _contention(form, exc):
    """A deadlock or serialization failure PostgreSQL still raises (raw SQL, another app's lock)
    is answered like a stale form, keeping what was typed; any other database error is raised."""
    if getattr(exc.__cause__, "sqlstate", None) not in CONTENTION:
        raise exc
    form.add_error(None, services.CHANGED_MEANWHILE)


def shown(kind, name, value):
    """A stored value of a `kind` record as the pages and the history show it."""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if name == "kind" and kind.choices is not None:
        return kind.choices(value).label if value in kind.choices.values else value
    return value


def _history(kind, obj):
    """The record's recorded changes, oldest first, as history entries: what happened, who, why,
    and each field's value before and after, as the audit events recorded them."""
    events = (
        AuditEvent.objects.filter(object_type=kind.object_type, object_id=str(obj.pk))
        .select_related("actor")
        .order_by("occurred_at", "pk")
    )
    entries = []
    for event in events:
        before, after = event.before or {}, event.after or {}
        changes = []
        if event.action.endswith(".updated"):
            changes = [
                (label, shown(kind, name, before.get(name)), shown(kind, name, after.get(name)))
                for name, label in kind.labels.items()
                if name in after and before.get(name) != after.get(name)
            ]
        verb = "added" if event.action.endswith(".created") else "changed"
        entries.append(
            {
                "title": f"{kind.noun.capitalize()} {verb}",
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "changes": changes,
            }
        )
    return entries


def _posted_revision(form):
    """The revision a posted form was drawn with, read as the form's own field reads it; None
    when it is missing or unreadable."""
    field_ = form.fields["expected_revision"]
    try:
        return field_.clean(
            field_.widget.value_from_datadict(form.data, form.files, "expected_revision")
        )
    except ValidationError:
        return None


def _stale(form, kind, pk):
    """A form refused by its own checks, on a page drawn before another change to the record:
    say so first, read now, after the form's checks."""
    current = kind.model.objects.filter(pk=pk).values_list("revision", flat=True).first()
    if _posted_revision(form) not in (None, current):
        form.add_error(None, kind.changed)


def _require_reader(kind, user):
    if kind.keepers_only:
        require_catalog_keeper(user)
    else:
        require_staff(user)


def _list(request, kind):
    _require_reader(kind, request.user)
    keeper = can_keep_catalog(request.user)
    rows = kind.model.objects.all()
    if kind is MARKER_PANELS:
        rows = rows.annotate(ready=Exists(offered_marker_panels().filter(panel_id=OuterRef("pk"))))
    return list_response(
        request,
        queryset=rows,
        columns=kind.columns,
        default_sort=kind.default_sort,
        form_class=kind.filter,
        search_fields=kind.search_fields,
        filter_fields=kind.filter_fields,
        template=kind.template,
        # A list under tabs is headed by its sidebar item; one with an item of its own, by itself.
        title=kind.title if kind.section == "Setup" else kind.section,
        placeholder=kind.placeholder,
        inline=kind.inline,
        present=kind.present,
        extra={
            "kind": kind,
            "can_keep_catalog": keeper,
            "is_panel": kind is MARKER_PANELS,
            "grid": {
                MARKER_PANELS.model: "catalog.marker_panels",
                MARKER_CHOICES.model: "catalog.marker_choices",
            }.get(kind.model, kind.grid),
            # The empty list's action, for those who may add a record only.
            "create_url": reverse(f"{kind.route}-create") if keeper else None,
        },
    )


def _facts(kind, obj):
    if kind.facts is not None:
        return kind.facts(obj)
    return [
        (label, shown(kind, name, getattr(obj, name)))
        for name, label in kind.labels.items()
        if name != "is_active"
        and (kind is not STAINS or name not in MARKER_FIELDS or obj.kind in MARKER_KINDS)
    ]


def _panel_comparison(panel, offered=None):
    members = marker_panel_members(current_marker_panel(panel))
    if offered is None:
        offered = offered_marker_stains().filter(
            stain_id__in=[member.stain.stain_id for member in members]
        )
    available = {row.stain_id: frozen(row) for row in offered}
    return [(member, available.get(member.stain.stain_id)) for member in members]


def _related(kind, obj, keeper):
    """What a record page shows beside its facts: a stain's revisions, newest first."""
    if kind.related is not None:
        return kind.related(obj, keeper)
    if kind is STAINS:
        revisions = list(obj.revisions.select_related("created_by").order_by("-sequence"))
        return {"related_template": "catalog/_stain_revisions.html", "revisions": revisions}
    if kind is MARKER_PANELS:
        comparison = _panel_comparison(obj)
        return {
            "related_template": "catalog/_panel_members.html",
            "panel_members": comparison,
            "needs_review": obj.is_active and any(row.status != "current" for row, _ in comparison),
        }
    if kind is REMOTE_SITES:
        return {
            "related_template": "catalog/_remote_site_users.html",
            "users": remote_sites.users([obj.pk])[obj.pk],
        }
    return {}


def _detail(request, kind, pk):
    # One reading for the access check and the whole page: the facts and the history agree.
    with one_reading():
        reader = reading_account(request)
        _require_reader(kind, reader)
        roles = menu_reading(request, reader)
        obj = get_object_or_404(kind.model, pk=pk)
        list_url = reverse(f"{kind.route}-list", query=return_list_params(request, kind.filter))
        has_revision_page = kind in (MARKER_CHOICES, MARKER_PANELS)
        keeper = bool(roles["user_roles"].intersection(KEEPER_ROLES))
        context = {
            "page_title": obj.name,
            "kind": kind,
            "section": kind.section,
            "list_url": list_url,
            "object": obj,
            "facts": _facts(kind, obj),
            "can_keep_catalog": keeper,
            "retired_notice": kind.retired,
            "history_url": reverse(f"{kind.route}-history", args=[pk])
            if has_revision_page
            else None,
            "history": () if has_revision_page else (kind.history or partial(_history, kind))(obj),
            **_related(kind, obj, keeper),
            **roles,
        }
    return render(request, "catalog/record_detail.html", context)


def _form_data(form, kind):
    return form.service_data() if kind is MARKER_PANELS else form.cleaned_data


def _form_template(kind):
    if kind is MARKER_PANELS:
        return "catalog/marker_panel_form.html"
    if kind is STAINS:
        return "catalog/stain_form.html"
    return "catalog/record_form.html"


def _create(request, kind):
    require_catalog_keeper(request.user)
    # Bound for every POST, an empty one included, so it says what is missing.
    kwargs = {}
    if kind is MARKER_PANELS:
        kwargs = {
            "actor_id": request.user.pk,
            "offered": list(offered_marker_stains()) if request.method != "POST" else (),
        }
    form = kind.form(request.POST if request.method == "POST" else None, **kwargs)
    list_url = reverse(f"{kind.route}-list")
    if request.method == "POST" and form.is_valid():
        try:
            obj = kind.create(actor=request.user, **_form_data(form, kind))
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, f"{obj.name} added.")
            return redirect(f"{kind.route}-detail", pk=obj.pk)
    title = f"New {kind.noun}"
    return render(
        request,
        _form_template(kind),
        {
            "page_title": title,
            "submit_label": f"Create {kind.noun}",
            "form": form,
            # What was typed is kept when a session limit signs the person out (accounts.kept).
            "keep": f"{kind.route.split(':')[1]}-new" if kind in KINDS else None,
            "crumbs": [(kind.section, None), (kind.title, list_url), (title, None)],
            "cancel_url": list_url,
        },
    )


def _edit(request, kind, pk):
    # The checked panel revision, its saved roster, and offered marker evidence agree.
    with one_reading() if kind is MARKER_PANELS else nullcontext():
        actor = reading_account(request) if kind is MARKER_PANELS else request.user
        require_catalog_keeper(actor)
        obj = get_object_or_404(kind.model, pk=pk)
        kwargs, comparison = {}, ()
        if kind is MARKER_PANELS:
            offered = list(offered_marker_stains())
            comparison = _panel_comparison(obj, offered)
            kwargs = {
                "actor_id": actor.pk,
                "offered": offered,
                "members": [r for r, _ in comparison],
            }
    # Read before validation, which copies the input onto the instance.
    name, code = obj.name, obj.code
    record_url = reverse(f"{kind.route}-detail", kwargs={"pk": obj.pk})
    form = kind.edit_form(
        request.POST if request.method == "POST" else None,
        instance=obj,
        initial={"expected_revision": obj.revision},
        **kwargs,
    )
    if request.method == "POST" and form.is_valid():
        try:
            kind.update(actor=request.user, **{kind.id_name: obj.pk}, **_form_data(form, kind))
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, "Changes recorded with their reason.")
            return redirect(record_url)
    elif form.is_bound:
        _stale(form, kind, obj.pk)
    return render(
        request,
        _form_template(kind),
        {
            "page_title": f"Edit {name}",
            "submit_label": "Save changes",
            "form": form,
            "object": obj,
            "code": code,
            "inactive_notice": kind.retired,
            "panel_members": comparison,
            "crumbs": [
                (kind.section, None),
                (kind.title, reverse(f"{kind.route}-list")),
                (name, record_url),
                ("Edit", None),
            ],
            "cancel_url": record_url,
        },
    )


def _views(kind):
    """The list, record, create and edit views of `kind`."""

    @login_required
    def list_view(request):
        return _list(request, kind)

    @transaction.non_atomic_requests  # one_reading opens its own transaction
    @login_required
    def detail_view(request, pk):
        return _detail(request, kind, pk)

    @login_required
    def create_view(request):
        return _create(request, kind)

    @login_required
    def edit_view(request, pk):
        return _edit(request, kind, pk)

    if kind is MARKER_PANELS:
        edit_view = transaction.non_atomic_requests(edit_view)
    return list_view, detail_view, create_view, edit_view


case_type_list, case_type_detail, case_type_create, case_type_edit = _views(CASE_TYPES)
procedure_list, procedure_detail, procedure_create, procedure_edit = _views(PROCEDURES)
fixative_list, fixative_detail, fixative_create, fixative_edit = _views(FIXATIVES)
priority_list, priority_detail, priority_create, priority_edit = _views(PRIORITIES)
sex_value_list, sex_value_detail, sex_value_create, sex_value_edit = _views(SEX_VALUES)


stain_list, stain_detail, stain_create, stain_edit = _views(STAINS)
marker_choice_list, marker_choice_detail, marker_choice_create, marker_choice_edit = _views(
    MARKER_CHOICES
)
marker_panel_list, marker_panel_detail, marker_panel_create, marker_panel_edit = _views(
    MARKER_PANELS
)
(
    deficiency_reason_list,
    deficiency_reason_detail,
    deficiency_reason_create,
    deficiency_reason_edit,
) = _views(DEFICIENCY_REASONS)
(
    amendment_category_list,
    amendment_category_detail,
    amendment_category_create,
    amendment_category_edit,
) = _views(AMENDMENT_CATEGORIES)
remote_site_list, remote_site_detail, remote_site_create, remote_site_edit = _views(REMOTE_SITES)


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def stain_revision(request, pk, sequence):
    """One revision of a stain: what it was after one saved change, as frozen, with its
    checksum. Every staff role reads it."""
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        roles = menu_reading(request, reader)
        stain = get_object_or_404(Stain, pk=pk)
        revision = get_object_or_404(
            stain.revisions.select_related("created_by"), sequence=sequence
        )
        saved_stain = frozen(revision)
        newest = stain.revisions.order_by("-sequence").values_list("sequence", flat=True).first()
        context = {
            "page_title": f"{stain.name}, revision {revision.sequence}",
            "crumb": f"Revision {revision.sequence}",
            "section": SECTION,
            "kind": STAINS,
            "stain": stain,
            "revision": revision,
            "frozen": saved_stain,
            "has_marker_details": saved_stain.kind in MARKER_KINDS,
            "is_newest": revision.sequence == newest,
            "list_url": reverse("catalog:stain-list"),
            **roles,
        }
    return render(request, "catalog/stain_revision.html", context)


def _marker_history(request, kind, pk):
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        roles = menu_reading(request, reader)
        record = get_object_or_404(kind.model, pk=pk)
        revisions = record.revisions.select_related("created_by").order_by("sequence")
        is_panel = kind is MARKER_PANELS
        if is_panel:
            revisions = revisions.prefetch_related("members__stain_revision")
        entries = [
            (
                revision,
                tuple(frozen(member.stain_revision) for member in revision.members.all())
                if is_panel
                else (),
            )
            for revision in revisions
        ]
    return render(
        request,
        "catalog/marker_history.html",
        {
            "page_title": "Revision history",
            "record": record,
            "kind": kind,
            "history": entries,
            "is_panel": is_panel,
            "record_url": reverse(f"{kind.route}-detail", args=[pk]),
            "list_url": reverse(f"{kind.route}-list"),
            **roles,
        },
    )


@transaction.non_atomic_requests
@login_required
def marker_choice_history(request, pk):
    return _marker_history(request, MARKER_CHOICES, pk)


@transaction.non_atomic_requests
@login_required
def marker_panel_history(request, pk):
    return _marker_history(request, MARKER_PANELS, pk)
