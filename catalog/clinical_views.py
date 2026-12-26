"""Staff pages of the clinical test catalog, the tabs of Clinical tests in Setup: the tests with
their result fields, reference intervals and versions, and the sections, specimen types and units
they name. Every staff role reads them; KEEPER_ROLES change them (catalog.services,
catalog.clinical_tests and catalog.reference_intervals check again, on the account as they hold it).
The four lists share the views of the other reference lists (catalog.views.Kind); a test's result
fields, intervals and versions have pages of their own."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Q, prefetch_related_objects
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from accounts.roles import require_staff
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AuditEvent

from . import clinical_forms as forms
from . import clinical_tests, reference_intervals, services
from .forms import StatusFilter
from .models import (
    ClinicalSection,
    ClinicalTest,
    ReferenceInterval,
    ResultField,
    ResultKind,
    SpecimenType,
    Unit,
)
from .permissions import require_catalog_keeper
from .views import Kind, _contention, _errors, _posted_revision, _views

SECTION = "Clinical tests"

SECTIONS = Kind(
    model=ClinicalSection,
    noun="clinical section",
    title="Sections",
    route="catalog:clinical-section",
    template="catalog/clinical_reference_list.html",
    form=forms.ClinicalSectionForm,
    edit_form=forms.ClinicalSectionEditForm,
    filter=StatusFilter,
    create=services.create_clinical_section,
    update=services.update_clinical_section,
    id_name="section_id",
    columns={"name": "name", "code": "code", "is_active": "is_active"},
    default_sort="name",
    search_fields=("name", "code"),
    placeholder="Name or code",
    labels={"name": "Name", "is_active": "Active"},
    empty_body="Add the parts of the laboratory that perform clinical tests, such as chemistry, "
    "hematology or microbiology, under the names your laboratory uses.",
    section=SECTION,
    grid="catalog.clinical-sections",
)
SPECIMEN_TYPES = Kind(
    model=SpecimenType,
    noun="specimen type",
    title="Specimen types",
    route="catalog:specimen-type",
    template="catalog/clinical_reference_list.html",
    form=forms.SpecimenTypeForm,
    edit_form=forms.SpecimenTypeEditForm,
    filter=StatusFilter,
    create=services.create_specimen_type,
    update=services.update_specimen_type,
    id_name="specimen_type_id",
    columns={
        "name": "name",
        "code": "code",
        "container": "container",
        "is_active": "is_active",
    },
    default_sort="name",
    search_fields=("name", "code", "container"),
    placeholder="Name, code or container",
    labels={"name": "Name", "container": "Container", "is_active": "Active"},
    empty_body="Add what clinical tests are performed on, such as serum or urine, with the "
    "container each arrives in.",
    section=SECTION,
    grid="catalog.specimen-types",
)
UNITS = Kind(
    model=Unit,
    noun="unit",
    title="Units",
    route="catalog:unit",
    template="catalog/clinical_reference_list.html",
    form=forms.UnitForm,
    edit_form=forms.UnitEditForm,
    filter=StatusFilter,
    create=services.create_unit,
    update=services.update_unit,
    id_name="unit_id",
    columns={"name": "name", "code": "code", "symbol": "symbol", "is_active": "is_active"},
    default_sort="name",
    search_fields=("name", "code", "symbol"),
    placeholder="Name, code or symbol",
    labels={"name": "Name", "symbol": "Symbol", "is_active": "Active"},
    empty_body="Add the units numeric results are reported in, such as mmol/L.",
    section=SECTION,
    grid="catalog.units",
)

TEST_LABELS = {
    "name": "Name",
    "section": "Section",
    "specimen_types": "Specimen types",
    "is_active": "Active",
}
FIELD_LABELS = {
    "name": "Name",
    "unit": "Unit",
    "decimals": "Decimal places",
    "choices": "Choices",
    "position": "Order",
    "is_active": "Active",
}


def _shown(value):
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, list):
        return ", ".join(value)
    return "" if value is None else str(value)


def _test_history(test):
    """The recorded changes to a test, its result fields and their reference intervals, oldest
    first. A section, specimen type or unit shows as the audit event kept it: by its code, and a
    unit by its symbol too. Neither ever changes."""
    fields = {str(pk): code for pk, code in test.fields.values_list("pk", "code")}
    intervals = ReferenceInterval.objects.filter(result_field__test=test)
    intervals = [str(pk) for pk in intervals.values_list("pk", flat=True)]
    events = (
        AuditEvent.objects.filter(
            Q(object_type=ClinicalTest._meta.label_lower, object_id=str(test.pk))
            | Q(object_type=ResultField._meta.label_lower, object_id__in=fields)
            | Q(object_type=ReferenceInterval._meta.label_lower, object_id__in=intervals)
        )
        .select_related("actor")
        .order_by("occurred_at", "pk")
    )
    entries = []
    for event in events:
        before, after = event.before or {}, event.after or {}
        if event.object_type == ReferenceInterval._meta.label_lower:
            done = "added" if event.action.endswith(".created") else "retired"
            entries.append(
                {
                    "title": f"Reference interval for {after['field']} {done}",
                    "at": event.occurred_at,
                    "actor": event.actor,
                    "reason": event.reason,
                    "changes": [],
                    "detail": f"{after['patients']}: {after['limits']}. Source: {after['source']}",
                }
            )
            continue
        is_field = event.object_type == ResultField._meta.label_lower
        noun = f"Result field {fields[event.object_id]}" if is_field else "Clinical test"
        added = event.action.endswith(".created")
        changes = []
        if not added:
            changes = [
                (label, _shown(before.get(name)), _shown(after.get(name)))
                for name, label in (FIELD_LABELS if is_field else TEST_LABELS).items()
                if name in after and before.get(name) != after.get(name)
            ]
        version = after.get("version")
        written = version and version != before.get("version")
        entries.append(
            {
                "title": f"{noun} {'added' if added else 'changed'}",
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "changes": changes,
                "detail": f"Version {version}" if written else None,
            }
        )
    return entries


def _test_facts(test):
    return [
        ("Name", test.name),
        ("Section", test.section.name),
        ("Specimen types", ", ".join(_type_text(row) for row in test.specimen_types.all())),
    ]


def _type_text(specimen_type):
    name, container = specimen_type.name, specimen_type.container
    return f"{name} ({container})" if container else name


def _test_related(test, keeper):
    fields = list(test.fields.select_related("unit").order_by("-is_active", "position", "pk"))
    return {
        "related_template": "catalog/_clinical_test_related.html",
        "fields": fields,
        "intervals": reference_intervals.of_test(test),
        "versions": list(test.versions.select_related("created_by").order_by("-sequence")),
        "can_change_fields": keeper and test.is_active,
    }


def _with_names(rows):
    """Each test of a list page with its section and specimen types, read together."""
    rows = list(rows)
    prefetch_related_objects(rows, "section", "specimen_types")
    return rows


TESTS = Kind(
    model=ClinicalTest,
    noun="clinical test",
    title="Tests",
    route="catalog:clinical-test",
    template="catalog/clinical_test_list.html",
    form=forms.ClinicalTestForm,
    edit_form=forms.ClinicalTestEditForm,
    filter=forms.ClinicalTestFilter,
    create=clinical_tests.create_test,
    update=clinical_tests.update_test,
    id_name="test_id",
    columns={
        "name": "name",
        "code": "code",
        "section": "section__name",
        "is_active": "is_active",
    },
    default_sort="name",
    search_fields=("name", "code"),
    placeholder="Name or code",
    labels=TEST_LABELS,
    filter_fields={"section": "section"},
    inline=("active", "section"),
    empty_body="Add the tests the clinical sections perform. Each needs a section and at least "
    "one specimen type, so add those first.",
    section=SECTION,
    present=_with_names,
    related=_test_related,
    facts=_test_facts,
    history=_test_history,
)

test_list, test_detail, test_create, test_edit = _views(TESTS)
section_list, section_detail, section_create, section_edit = _views(SECTIONS)
specimen_type_list, specimen_type_detail, specimen_type_create, specimen_type_edit = _views(
    SPECIMEN_TYPES
)
unit_list, unit_detail, unit_create, unit_edit = _views(UNITS)


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def test_version(request, pk, sequence):
    """One version of a test, drawn from what was frozen and never from the current records."""
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        roles = menu_reading(request, reader)
        test = get_object_or_404(ClinicalTest, pk=pk)
        version = get_object_or_404(test.versions.select_related("created_by"), sequence=sequence)
        frozen = version.data["test"]
        context = {
            "page_title": f"{test.name}, version {sequence}",
            "crumb": f"Version {sequence}",
            "section": SECTION,
            "kind": TESTS,
            "test": test,
            "version": version,
            "frozen": frozen,
            "specimen_types": ", ".join(
                f"{row['name']} ({row['container']})" if row["container"] else row["name"]
                for row in frozen["specimen_types"]
            ),
            "fields": [
                {**row, "kind_label": ResultKind(row["kind"]).label} for row in frozen["fields"]
            ],
            "is_newest": clinical_tests.latest_version(test).pk == version.pk,
            "list_url": reverse("catalog:clinical-test-list"),
            **roles,
        }
    return render(request, "catalog/clinical_test_version.html", context)


def _field_page(request, test, form, *, title, submit_label, field=None):
    test_url = reverse("catalog:clinical-test-detail", args=[test.pk])
    return render(
        request,
        "catalog/result_field_form.html",
        {
            "page_title": title,
            "submit_label": submit_label,
            "form": form,
            "test": test,
            "object": field,
            "inactive_notice": "This result field is retired. Tick Active to use it again.",
            "crumbs": [
                (SECTION, None),
                (TESTS.title, reverse("catalog:clinical-test-list")),
                (test.name, test_url),
                (title, None),
            ],
            "cancel_url": test_url,
        },
    )


def _retired(request, test):
    messages.error(request, clinical_tests.TEST_RETIRED)
    return redirect("catalog:clinical-test-detail", pk=test.pk)


@login_required
def field_create(request, pk):
    require_catalog_keeper(request.user)
    test = get_object_or_404(ClinicalTest, pk=pk)
    if request.method != "POST" and not test.is_active:
        return _retired(request, test)
    form = forms.ResultFieldForm(
        request.POST if request.method == "POST" else None,
        initial={"position": clinical_tests.next_position(test)},
    )
    if request.method == "POST" and form.is_valid():
        try:
            field = clinical_tests.add_field(
                actor=request.user, test_id=test.pk, **form.cleaned_data
            )
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, f"{field.name} added to {test.name}.")
            return redirect("catalog:clinical-test-detail", pk=test.pk)
    return _field_page(
        request, test, form, title="New result field", submit_label="Add result field"
    )


@login_required
def field_edit(request, pk, field_pk):
    require_catalog_keeper(request.user)
    test = get_object_or_404(ClinicalTest, pk=pk)
    field = get_object_or_404(ResultField, pk=field_pk, test=test)
    if request.method != "POST" and not test.is_active:
        return _retired(request, test)
    # Read before validation, which copies the input onto the instance.
    title, revision = f"Edit {field.name}", field.revision
    form = forms.ResultFieldEditForm(
        request.POST if request.method == "POST" else None,
        instance=field,
        initial={"expected_revision": revision},
    )
    if request.method == "POST" and form.is_valid():
        try:
            clinical_tests.update_field(actor=request.user, field_id=field.pk, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, "Changes recorded with their reason.")
            return redirect("catalog:clinical-test-detail", pk=test.pk)
    elif form.is_bound and _posted_revision(form) not in (None, revision):
        form.add_error(None, clinical_tests.FIELD_CHANGED)
    return _field_page(request, test, form, title=title, submit_label="Save changes", field=field)


def _interval_page(request, test, field, form, *, title, submit_label, interval=None):
    test_url = reverse("catalog:clinical-test-detail", args=[test.pk])
    return render(
        request,
        "catalog/reference_interval_form.html",
        {
            "page_title": title,
            "submit_label": submit_label,
            "form": form,
            "test": test,
            "field": field,
            "interval": interval,
            "crumbs": [
                (SECTION, None),
                (TESTS.title, reverse("catalog:clinical-test-list")),
                (test.name, test_url),
                (title, None),
            ],
            "cancel_url": test_url,
        },
    )


def _back_to(request, test, message):
    messages.error(request, message)
    return redirect("catalog:clinical-test-detail", pk=test.pk)


@login_required
def interval_create(request, pk, field_pk):
    require_catalog_keeper(request.user)
    test = get_object_or_404(ClinicalTest, pk=pk)
    field = get_object_or_404(
        ResultField.objects.select_related("unit"),
        pk=field_pk,
        test=test,
        kind=ResultKind.NUMERIC,
    )
    if request.method != "POST" and not (test.is_active and field.is_active):
        return _back_to(
            request,
            test,
            reference_intervals.FIELD_RETIRED
            if test.is_active
            else reference_intervals.TEST_RETIRED,
        )
    form = forms.ReferenceIntervalForm(
        request.POST if request.method == "POST" else None,
        initial={"expected_revision": field.revision},
    )
    if request.method == "POST" and form.is_valid():
        try:
            reference_intervals.add_interval(
                actor=request.user, field_id=field.pk, **form.cleaned_data
            )
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, f"Reference interval added to {field.name}.")
            return redirect("catalog:clinical-test-detail", pk=test.pk)
    return _interval_page(
        request,
        test,
        field,
        form,
        title="New reference interval",
        submit_label="Add reference interval",
    )


@login_required
def interval_retire(request, pk, interval_pk):
    require_catalog_keeper(request.user)
    test = get_object_or_404(ClinicalTest, pk=pk)
    interval = get_object_or_404(
        ReferenceInterval.objects.select_related("result_field", "unit", "sex"),
        pk=interval_pk,
        result_field__test=test,
    )
    if request.method != "POST" and not (test.is_active and interval.is_active):
        return _back_to(
            request,
            test,
            reference_intervals.ALREADY_RETIRED
            if test.is_active
            else reference_intervals.TEST_RETIRED,
        )
    form = forms.RetireIntervalForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            reference_intervals.retire_interval(
                actor=request.user, interval_id=interval.pk, **form.cleaned_data
            )
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, "Reference interval retired.")
            return redirect("catalog:clinical-test-detail", pk=test.pk)
    return _interval_page(
        request,
        test,
        interval.result_field,
        form,
        title="Retire reference interval",
        submit_label="Retire reference interval",
        interval=interval,
    )
