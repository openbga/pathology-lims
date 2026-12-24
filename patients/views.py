"""Staff pages for patients: the Patients list, Find a patient, a patient's page with its
identifiers and history, the reveals of its identifying details, and the forms that record and
change it. No portal page shows a patient (the client portal shows reports, a later item).

Every staff role reads a patient's number, sex, age, status and history; the age is the age range
for every reader (patients.ages); the clinical age is shown only with the date of birth's reveal.
Staff who may see patient information (core.patient_information.may_view: a laboratory role and
"Can view patient information") also see which identifying details are recorded and reveal them
one at a time. A reveal is a POST: it holds the acting account, checks the permission, asks the
laboratory's confirmation before the first reveal in a session where it is on
(core.reveal_confirmation.may_reveal, decided in the reveal's transaction before anything is read),
reads the one detail and notes the read (core.access, kind "revealed"), and its answer is never
stored by the browser. A page that shows several details at once (Correct details, a search by
name) is a reveal of each patient it shows on the same terms.

What a template gets. PatientFacts, NamedPatient (to a viewer), RecordedDetails and IdentifierRow
(to a viewer), the history's entries and plain text, never a patient, an identifier or a queryset of
either, except the form that corrects a patient's details, for a reader who may see them. The
Patients list is read here and given to core.lists as a page of PatientFacts with a count
(`page_of`), so the list helper never holds a query of patients. The boundary gate
(patients/tests/test_patient_pages_give_each_reader_only_its_facts.py) requests every mounted page
with each method as staff without the permission and fails on anything else, in any context layer
or helper input. Every view wears core.patient_information.handles_patient_information, and the
project's error reports keep to metadata for every request under these pages, also one refused
before its view (core.patient_information.Reporter). Nothing marked goes into an
address, a page title, a message or an error: pages name a patient by its number, marked
"Demonstration" wherever it is shown for an invented patient of the demonstration seed.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import BigIntegerField
from django.db.models.functions import Cast, Substr
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.formats import date_format
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from accounts.acting import hold_actor, holding
from accounts.roles import require_staff
from core import access, reveal_confirmation, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.forms import SearchFilter
from core.grids import GridRequest, chosen_query
from core.ids import whole_number
from core.lab_profile_views import menu_reading
from core.lists import list_response, presented_page_of, return_list_params
from core.models import AccessKind
from core.patient_information import handles_patient_information, may_view

from . import merging
from .ages import age_on, lab_today
from .forms import (
    DuplicateFilter,
    FindForm,
    IdentifierCorrectionForm,
    IdentifierForm,
    MergeChoiceForm,
    MergeForm,
    NameSearchForm,
    PatientEditForm,
    PatientFilter,
    PatientForm,
    StatusForm,
)
from .history import CORRECTION_DETAILS, _earlier_detail, patient_history
from .models import (
    ADDRESS_FIELDS,
    NUMBER_PREFIX,
    Patient,
    PatientCorrection,
    PatientIdentifier,
    PatientMerge,
)
from .permissions import (
    KEEPER_ROLES,
    NEEDS_PERMISSION,
    can_keep_patients,
    reading_may_see,
    require_patient_corrector,
    require_patient_keeper,
)
from .selectors import (
    _find_by_name,
    _identifier_rows,
    facts_rows,
    find_patients,
    offered_schemes,
    patient_by_number,
    possible_duplicates,
    recorded_details,
)
from .services import (
    ALREADY_HELD,
    CORRECT_ACTIVE,
    IDENTIFIER_CHANGED,
    LAST_IDENTIFIER,
    PATIENT_CHANGED,
    PATIENT_INACTIVE,
    SCHEME_RETIRED,
    DuplicateIdentifier,
    add_identifier,
    correct_identifier,
    create_patient,
    read_confirmation,
    set_identifier_status,
    set_patient_status,
    update_patient,
)

# The number sorts by its sequence, not as text: PT-999999 comes before PT-1000000.
COLUMNS = {"number": "number_order", "recorded": "created_at", "is_active": "is_active"}
INACTIVE_PATIENT = (
    "This patient is inactive. The record and its history stay readable; it is not offered for "
    "new records."
)
INACTIVE_IDENTIFIER = "This identifier is inactive. It stays in the patient's history."
NO_SCHEME = (
    "The laboratory has no active patient identifier scheme. A supervisor adds or reactivates one "
    "under Identifier schemes before an identifier is added."
)
FORGET_TEXT = "Hidden after leaving the page. Reveal it again from the patient's page."
FORGET_RESULTS = "Hidden after leaving the page. Search again to see the patients found."
FORGET_FORM = "Hidden after leaving the page. Open Correct details again to see the details."


def patient_view(view):
    """What every page of this app wears, outermost first: never stored by the browser, and an
    error report of its request shows nothing it handled (handles_patient_information)."""
    return never_cache(handles_patient_information(view))


def _no_store(response):
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    return response


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        aliases = {
            "value": "identifier_value",
            "scheme": "identifier_scheme",
            "system": "identifier_system",
        }
        for name, errors in exc.message_dict.items():
            if name not in form.fields:
                name = aliases.get(name, name)
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


def _offered(data, exc):
    """The posted data, drawn again with the "save anyway" box: the hidden field carries the
    signed token of what this notice shows, and the box is cleared, so the person confirms what
    this page shows."""
    data = data.copy()
    data["confirm_duplicates_offered"] = exc.confirmation
    data.pop("confirm_duplicates", None)
    return data


def _confirmation(form):
    """When the person ticked "save anyway" on a notice whose token this application signed, the
    flag and the token, for the service to compare with what holds now under its lock."""
    token = form.data.get("confirm_duplicates_offered", "")
    if form.cleaned_data.get("confirm_duplicates") and read_confirmation(token) is not None:
        return {"confirm_duplicates": True, "confirmation": token}
    return {}


def _holders(request, exc):
    """The patients a DuplicateIdentifier names (their facts), by number, for the page's notice.
    Each is a patient found by an identifier the person typed, so each is noted as found
    (core.access, with the answer that shows the notice)."""
    seen = {}
    for found in exc.holders.values():
        for row in found:
            seen.setdefault(row.pk, row)
    rows = sorted(seen.values(), key=lambda row: (len(row.number), row.number))
    for row in rows:
        access.note(request, AccessKind.FOUND, target=Patient(pk=row.pk))
    return rows


def _revision_of(model, pk):
    """The record's revision as it stands now (None when it is gone)."""
    return model.objects.filter(pk=pk).values_list("revision", flat=True).first()


def _stale(form, current, message):
    """A form refused by its own checks (a missing reason, say), on a page drawn before someone
    else saved the record: say so as well (`current`, the record's revision read now)."""
    field = form.fields.get("expected_revision")
    if field is None:
        return
    try:
        name = form.add_prefix("expected_revision")
        posted = field.clean(field.widget.value_from_datadict(form.data, form.files, name))
    except ValidationError:
        return
    if current is not None and posted != current:
        form.add_error(None, message)


def _detail_url(pk):
    return reverse("patients:detail", kwargs={"pk": pk})


def _facts_of(pk):
    """The facts of patient `pk` (PatientFacts, the age as its range), or a 404."""
    found = facts_rows(Patient.objects.filter(pk=pk))
    if not found:
        raise Http404("No such patient.")
    return found[0]


def _crumbs(patient, last):
    return [
        ("Patients", reverse("patients:list")),
        (patient.number, _detail_url(patient.pk)),
        (last, None),
    ]


# --- Patients list ------------------------------------------------------------------------------


def _list_choices(request):
    """Only explicit, validated list choices may follow a redirect that removes a search."""
    choices = chosen_query(request)
    choices.pop("q")
    filters = PatientFilter(choices)
    try:
        # Leave the fallback blank so an unsupported sort cannot become an explicit choice.
        grid = GridRequest.parse(choices, COLUMNS, default_sort="")
    except ValueError:
        return None
    page = whole_number(grid.page_number)
    if not page or ("sort" in choices and not grid.sort) or not filters.is_valid():
        return None
    sex = filters.cleaned_data["sex"]
    validated = {
        "active": filters.cleaned_data["active"],
        "sex": sex.pk if sex else "",
        "page": page,
        "sort": grid.sort,
        "per_page": grid.per_page,
    }
    return {key: value for key, value in validated.items() if key in choices}


def _list_page(cleaned, grid):
    """One page of the Patients list, read here so that no general helper holds a patient or a
    query of them (core.lists, page_of): the patients the valid filters (`cleaned`; None when they
    are invalid, and then none) keep, sorted and paged as `grid` asks, read by id, each page's rows
    then read as PatientFacts (the age as its range), and a paginator holding the count only. The
    count, the page's ids and their facts are one reading (core.concurrency.one_reading), so a row
    another person changes meanwhile is shown as the filter found it, never against it."""
    found = Patient.objects.annotate(
        number_order=Cast(Substr("number", len(NUMBER_PREFIX) + 1), BigIntegerField())
    )
    if cleaned is None:
        found = found.none()
    else:
        if cleaned.get("active") in {"yes", "no"}:
            found = found.filter(is_active=cleaned["active"] == "yes")
        if cleaned.get("sex"):
            found = found.filter(sex=cleaned["sex"])
    field = COLUMNS[grid.sort.removeprefix("-")]
    ordered = found.order_by(("-" if grid.sort.startswith("-") else "") + field, "pk")
    with one_reading():
        page = Paginator(ordered.values_list("pk", flat=True), grid.per_page).get_page(
            grid.page_number
        )
        ids = list(page.object_list)
        rows = {row.pk: row for row in facts_rows(Patient.objects.filter(pk__in=ids))}
    return presented_page_of(
        [rows[pk] for pk in ids if pk in rows],
        number=page.number,
        count=page.paginator.count,
        per_page=grid.per_page,
    )


@transaction.non_atomic_requests  # _list_page's one_reading opens its own transaction
@patient_view
@login_required
def patient_list(request):
    """Every staff role. The page is read here (_list_page): the list helper and the template get
    PatientFacts and counts, never a patient or a query of them."""
    require_staff(request.user)
    if "q" in request.GET:
        # The list has no free-text search: a search typed into an address is dropped, not drawn
        # back into the page or carried into its links.
        params = _list_choices(request)
        if params is None:
            return HttpResponseBadRequest(
                "Invalid patient list options.", content_type="text/plain"
            )
        return redirect(reverse("patients:list", query=params))
    return list_response(
        request,
        page_of=_list_page,
        columns=COLUMNS,
        default_sort="-recorded",
        form_class=PatientFilter,
        template="patients/patient_list.html",
        title="Patients",
        inline=("active", "sex"),
        extra={
            "can_keep_patients": can_keep_patients(request.user),
            "can_see_duplicates": may_view(request.user),
            "find_form": FindForm(prefix="find"),
        },
    )


# --- Find a patient -----------------------------------------------------------------------------


def _quiet(form_class, bound, prefix):
    """`bound`'s errors on an empty form of the same kind: what was typed is never written back
    into the page, also when the search is refused by its own checks, and the errors are their
    messages only (patients.forms.MessagesOnly), never what was typed."""
    if bound is None or not bound.is_bound:
        return form_class(prefix=prefix)
    errors = bound.errors
    empty = form_class(prefix=prefix)
    empty._errors = errors
    return empty


@patient_view
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def patient_find(request):
    """Find a patient: by number or exact identifier for every staff role, by name and date of
    birth for staff who may see patient information. Both are posted, so nothing typed goes into
    the address, and neither writes what was typed back into the page. A patient found by an
    identifier is noted as found; one found by name is a reveal of its name and date of birth,
    noted as revealed, after the laboratory's confirmation where it asks for one."""
    require_staff(request.user)
    viewer = may_view(request.user)
    search = request.POST.get("search") if request.method == "POST" else None
    find_form = FindForm(request.POST if search == "identifier" else None, prefix="find")
    name_form = NameSearchForm(request.POST if search == "name" else None, prefix="name")
    results = None
    named = False
    more = False
    if search == "name" and not viewer:
        raise PermissionDenied(NEEDS_PERMISSION)
    if search == "identifier" and find_form.is_valid():
        found = find_patients(
            request.user, find_form.cleaned_data["text"], find_form.cleaned_data.get("scheme")
        )
        results = [{"facts": row} for row in found.patients]
        more = found.more
        for row in found.by_identifier:
            access.note(request, AccessKind.FOUND, target=Patient(pk=row.pk))
    elif search == "name" and name_form.is_valid():
        with transaction.atomic():
            actor = hold_actor(request.user)
            if actor is None or not may_view(actor):
                raise PermissionDenied(NEEDS_PERMISSION)
            if not reveal_confirmation.may_reveal(request):
                return reveal_confirmation_views.ask(request)
            patients, more = _find_by_name(
                actor,
                name_form.cleaned_data["family_name"],
                name_form.cleaned_data.get("given_names") or "",
                name_form.cleaned_data.get("birth_date"),
            )
            results = [
                {
                    "facts": row.facts,
                    "name": row.name,
                    "other_names": row.other_names,
                    "birth_date": row.birth_date,
                    "birth_date_estimated": row.birth_date_estimated,
                }
                for row in patients
            ]
        named = True
        for row in patients:
            access.note(request, AccessKind.REVEALED, target=Patient(pk=row.facts.pk))
    find_form = _quiet(FindForm, find_form, "find")
    name_form = _quiet(NameSearchForm, name_form, "name")
    response = render(
        request,
        "patients/patient_find.html",
        {
            "page_title": "Find a patient",
            "crumbs": [("Patients", reverse("patients:list")), ("Find a patient", None)],
            "find_form": find_form,
            "name_form": name_form if viewer else None,
            "search": search,
            "results": results,
            "named": named,
            "more": more,
            "forget_text": FORGET_RESULTS,
            "can_keep_patients": can_keep_patients(request.user),
        },
    )
    return _no_store(response)


# --- A patient's page ---------------------------------------------------------------------------


@transaction.non_atomic_requests  # one_reading opens its own transaction
@patient_view
@login_required
def patient_detail(request, pk):
    # One reading for the access check and the whole page: facts, identifiers and history agree.
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        roles = menu_reading(request, reader)
        viewer = reading_may_see(roles["user_roles"], roles["user_capabilities"])
        shown = _facts_of(pk)
        merged_into = (
            PatientMerge.objects.filter(merged_id=pk)
            .values("kept_id", "kept_number", "recorded_at")
            .first()
        )
        merged_from = list(
            PatientMerge.objects.filter(kept_id=pk)
            .order_by("recorded_at", "pk")
            .values("merged_id", "merged_number", "recorded_at")
        )
        keeper = not merged_into and bool(roles["user_roles"].intersection(KEEPER_ROLES))
        survivor = None
        if merged_into:
            survivor_id = merging.linked_patient_ids(reader, pk)[0]
            if survivor_id != merged_into["kept_id"]:
                survivor = _facts_of(survivor_id)
        identifiers = _identifier_rows(reader, pk) if viewer else []
        context = {
            "page_title": shown.number,
            "list_url": reverse("patients:list", query=return_list_params(request, PatientFilter)),
            "patient": shown,
            "viewer": viewer,
            # Which details are recorded, and the identifiers masked: for a viewer only.
            "details": recorded_details(reader, pk) if viewer else None,
            "identifiers": identifiers,
            "names_system": any(row.system for row in identifiers),
            "identifier_count": PatientIdentifier.objects.filter(
                patient_id=pk, is_active=True
            ).count(),
            "can_keep_patients": keeper,
            "can_correct_patients": keeper and viewer,
            "inactive_notice": INACTIVE_PATIENT,
            "inactive_identifier": INACTIVE_IDENTIFIER,
            "history": patient_history(reader, pk),
            "merged_into": merged_into,
            "merged_from": merged_from,
            "survivor": survivor,
            "related_cases": _related_cases(reader, pk) if merged_from and not merged_into else (),
            "can_merge": keeper and viewer and merging.may_merge(reader),
            **roles,
        }
    access.note(request, AccessKind.RECORD, target=Patient(pk=pk))
    return render(request, "patients/patient_detail.html", context)


# --- Reveals ------------------------------------------------------------------------------------


def _name_lines(patient):
    return [" ".join(part for part in (patient.given_names, patient.family_name) if part)]


def _birth_date_lines(patient):
    """The date of birth and the clinical age today: the one place a patient's page shows a
    clinical age, on the reveal's terms (patients.ages)."""
    if patient.birth_date is None:
        return []
    text = date_format(patient.birth_date, "DATE_FORMAT")
    age = age_on(patient.birth_date, lab_today(), estimated=patient.birth_date_estimated)
    return [
        f"{text} (estimated)" if patient.birth_date_estimated else text,
        f"Age today: {age}" if age else "",
    ]


# detail in the address: the columns of a patient it reads, and nothing else.
DETAIL_COLUMNS = {
    "name": ("given_names", "family_name"),
    "other-names": ("other_names",),
    "birth-date": ("birth_date", "birth_date_estimated"),
    "address": ADDRESS_FIELDS,
    "phone": ("phone",),
}
# detail in the address: (label, the lines it shows). Each is one reveal.
DETAILS = {
    "name": ("Name", _name_lines),
    "other-names": ("Other names", lambda patient: [patient.other_names]),
    "birth-date": ("Date of birth", _birth_date_lines),
    "address": ("Address", lambda patient: patient.address_lines()),
    "phone": ("Phone", lambda patient: [patient.phone]),
}


def _revealed(request, *, label, lines, patient):
    """The answer to a reveal: an HTMX fragment, or a small page without JavaScript, which names
    the patient by number (and marks a demonstration record). Never stored."""
    back = _detail_url(patient.pk)
    context = {"label": label, "lines": [line for line in lines if line], "back": back}
    if request.headers.get("HX-Request"):
        response = render(request, "patients/_revealed.html", context)
    else:
        context |= {
            "page_title": label,
            "patient": patient,
            "forget_text": FORGET_TEXT,
            "crumbs": _crumbs(patient, label),
        }
        response = render(request, "patients/revealed.html", context)
    return _no_store(response)


def _deciding_reveal(request):
    """Inside the reveal's transaction: the acting account held, the permission checked on it, and
    the laboratory's confirmation decided. Returns (the account as held, None) to go on and read,
    or (None, the answer to give instead of the reveal: the confirmation page)."""
    actor = hold_actor(request.user)  # before the rule's lock (accounts.acting)
    if actor is None or not may_view(actor):
        raise PermissionDenied(NEEDS_PERMISSION)
    if not reveal_confirmation.may_reveal(request):
        return None, reveal_confirmation_views.ask(request)
    return actor, None


def _case_of(request):
    """The case a name reveal was sent from (`?case=` on the case's page), as an id, or None."""
    from core.ids import whole_number

    return whole_number(request.GET.get("case", ""))


def _deciding_case_reveal(request, pk, case_id):
    """The name of patient `pk` revealed from case `case_id`'s page, inside the reveal's
    transaction: the acting account held, then what lets it see that case's patient information
    (emergency.access.locked_grant: "Can view patient information", or its use of emergency access
    in force on that case, held and read again under its lock), refused before anything is looked
    up; then the case, which must be one it may open and name this patient; then the laboratory's
    confirmation. Returns (the use as decided, or None for the capability, None) to go on and
    read, or (None, the confirmation page)."""
    from cases.selectors import case_records, readable_cases
    from emergency import access as emergency

    actor = hold_actor(request.user)  # before the rule's lock (accounts.acting)
    grant = emergency.locked_grant(actor, case_id) if actor is not None else None
    if grant is None:
        raise PermissionDenied(NEEDS_PERMISSION)
    # The capability reveals on a cancelled case's page too (case_records); a use of emergency
    # access gives nothing on a cancelled case (readable_cases leaves it out).
    cases = readable_cases(actor) if emergency.use_of(grant) is not None else case_records(actor)
    if not cases.filter(pk=case_id, patient_id=pk).exists():
        raise Http404("No such case of this patient.")
    if not reveal_confirmation.may_reveal(request):
        return None, reveal_confirmation_views.ask(request)
    return emergency.use_of(grant), None


@patient_view
@login_required
@require_POST
def patient_reveal(request, pk, detail):
    """One identifying detail of a patient, for staff who may see patient information. The name
    sent from a case's page (`?case=`) is decided for that case: also by a use of emergency
    access in force on it, the read then noted marked with the use (emergency.access)."""
    if detail not in DETAILS:
        raise Http404("No such detail.")
    require_staff(request.user)
    label, read = DETAILS[detail]
    case_id = _case_of(request) if detail == "name" else None
    use = None
    with transaction.atomic():
        if case_id is None:
            _actor, asked = _deciding_reveal(request)
        else:
            use, asked = _deciding_case_reveal(request, pk, case_id)
        if asked is not None:
            return asked
        # Only the columns the detail shows are read (DETAIL_COLUMNS).
        lines = read(get_object_or_404(Patient.objects.only(*DETAIL_COLUMNS[detail]), pk=pk))
        shown = _facts_of(pk)
        if use is not None:
            # A read a use gave is recorded while the use is held, dated by its decision, and
            # answered in the same transaction: a failure producing the answer rolls the record
            # back (core.access.record_now).
            access.note_read(request, AccessKind.REVEALED, target=Patient(pk=pk), emergency_use=use)
            return _revealed(request, label=label, lines=lines, patient=shown)
    access.note(request, AccessKind.REVEALED, target=Patient(pk=pk))
    return _revealed(request, label=label, lines=lines, patient=shown)


@patient_view
@login_required
@require_POST
def identifier_reveal(request, pk):
    """One identifier's value, for staff who may see patient information."""
    require_staff(request.user)
    with transaction.atomic():
        _actor, asked = _deciding_reveal(request)
        if asked is not None:
            return asked
        identifier = get_object_or_404(PatientIdentifier.objects.select_related("scheme"), pk=pk)
        label, lines = identifier.scheme.name, [identifier.value]
        shown = _facts_of(identifier.patient_id)
    access.note(request, AccessKind.REVEALED, target=identifier, patient_id=shown.pk)
    return _revealed(request, label=label, lines=lines, patient=shown)


@patient_view
@login_required
@require_POST
def correction_reveal(request, pk, detail):
    """One identifying detail as it stood before a correction of the patient's details
    (patients.history.CORRECTION_DETAILS), for staff who may see patient information: a reveal
    on the same terms as a current detail's, noted against the correction."""
    if detail not in CORRECTION_DETAILS:
        raise Http404("No such detail.")
    require_staff(request.user)
    with transaction.atomic():
        actor, asked = _deciding_reveal(request)
        if asked is not None:
            return asked
        earlier = _earlier_detail(actor, pk, detail)
        if earlier is None:
            raise Http404("No such correction of that detail.")
        shown = _facts_of(earlier.patient)
    access.note(
        request,
        AccessKind.REVEALED,
        target=PatientCorrection(pk=earlier.correction),
        patient_id=earlier.patient,
    )
    return _revealed(
        request,
        label=f"{earlier.label} before this correction",
        lines=earlier.lines,
        patient=shown,
    )


# --- Record and correct -------------------------------------------------------------------------


@patient_view
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def patient_create(request):
    require_patient_keeper(request.user)
    data = request.POST if request.method == "POST" else None
    duplicates = data is not None and bool(data.get("confirm_duplicates_offered"))
    form = PatientForm(data, duplicates=duplicates)
    holders = []
    back = reverse("patients:list")
    if request.method == "POST" and form.is_valid():
        try:
            patient = create_patient(
                actor=request.user,
                identifiers=form.identifiers(),
                **_confirmation(form),
                **form.details(),
            )
        except DuplicateIdentifier as exc:
            holders = _holders(request, exc)
            form = PatientForm(_offered(data, exc), duplicates=True)
            form.is_valid()  # cleaned again; the notice above the form says why it waits
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, f"Patient {patient.number} recorded.")
            return redirect("patients:detail", pk=patient.pk)
    return _no_store(
        render(
            request,
            "patients/patient_form.html",
            {
                "page_title": "New patient",
                "submit_label": "Record patient",
                "form": form,
                "crumbs": [("Patients", back), ("New patient", None)],
                "cancel_url": back,
                "holders": holders,
            },
        )
    )


@patient_view
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def patient_edit(request, pk):
    """Correct details. The form shows every identifying detail, so opening it, or drawing it again
    after a refused save, is a reveal of the patient: decided and noted as one. The form is the
    one place a template gets the patient, and only after the permission is checked."""
    require_patient_corrector(request.user)
    record_url = _detail_url(pk)
    with transaction.atomic():
        actor = hold_actor(request.user)
        if actor is None:
            raise PermissionDenied("Your role does not permit this action.")
        require_patient_corrector(actor)
        if not reveal_confirmation.may_reveal(request):
            return reveal_confirmation_views.ask(request)
        patient = get_object_or_404(
            Patient.objects.select_related("sex"), pk=pk, merged_into__isnull=True
        )
        initial = {"expected_revision": patient.revision}
        data = request.POST if request.method == "POST" else None
        form = PatientEditForm(data, instance=patient, initial=initial, current_sex=patient.sex_id)
        if data is not None and form.is_valid():
            try:
                update_patient(
                    actor=actor,
                    patient_id=pk,
                    expected_revision=form.cleaned_data["expected_revision"],
                    reason=form.cleaned_data["reason"],
                    **form.details(),
                )
            except Patient.DoesNotExist:
                raise Http404("No such patient.") from None
            except ValidationError as exc:
                _errors(form, exc)
            else:
                messages.success(request, "Corrections recorded with their reason.")
                return redirect(record_url)
        elif data is not None:
            _stale(form, _revision_of(Patient, pk), PATIENT_CHANGED)
        shown = _facts_of(pk)
        response = render(
            request,
            "patients/patient_form.html",
            {
                "page_title": f"Correct {shown.number}",
                "submit_label": "Save corrections",
                "form": form,
                "patient": shown,
                "forget_text": FORGET_FORM,
                "inactive_notice": INACTIVE_PATIENT,
                "crumbs": _crumbs(shown, "Correct details"),
                "cancel_url": record_url,
                "holders": [],
            },
        )
    access.note(request, AccessKind.REVEALED, target=Patient(pk=pk))
    return _no_store(response)


@patient_view
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def patient_status(request, pk):
    """Deactivate or reactivate a patient, with a reason. Shows the number, sex and age only."""
    require_patient_keeper(request.user)
    patient = _facts_of(pk)
    if PatientMerge.objects.filter(merged_id=pk).exists():
        raise Http404("This patient record stays merged.")
    data = request.POST if request.method == "POST" else None
    duplicates = data is not None and bool(data.get("confirm_duplicates_offered"))
    form = StatusForm(data, initial={"expected_revision": patient.revision}, duplicates=duplicates)
    activating = not patient.is_active
    holders = []
    if data is not None and form.is_valid():
        try:
            set_patient_status(
                actor=request.user,
                patient_id=pk,
                expected_revision=form.cleaned_data["expected_revision"],
                is_active=activating,
                reason=form.cleaned_data["reason"],
                **_confirmation(form),
            )
        except DuplicateIdentifier as exc:
            holders = _holders(request, exc)
            form = StatusForm(_offered(data, exc), duplicates=True)
            form.is_valid()
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(
                request,
                f"Patient {patient.number} {'reactivated' if activating else 'deactivated'}.",
            )
            return redirect(_detail_url(pk))
    elif data is not None:
        _stale(form, _revision_of(Patient, pk), PATIENT_CHANGED)
    verb = "Reactivate" if activating else "Deactivate"
    return _no_store(
        render(
            request,
            "patients/status_form.html",
            {
                "page_title": f"{verb} {patient.number}",
                "submit_label": f"{verb} patient",
                "form": form,
                "patient": patient,
                "activating": activating,
                "crumbs": _crumbs(patient, verb),
                "cancel_url": _detail_url(pk),
                "holders": holders,
            },
        )
    )


# --- Identifiers --------------------------------------------------------------------------------


@patient_view
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def identifier_add(request, pk):
    require_patient_keeper(request.user)
    patient = _facts_of(pk)
    if PatientMerge.objects.filter(merged_id=pk).exists():
        raise Http404("This patient record stays merged.")
    data = request.POST if request.method == "POST" else None
    duplicates = data is not None and bool(data.get("confirm_duplicates_offered"))
    form = IdentifierForm(data, duplicates=duplicates)
    holders = []
    if data is not None and form.is_valid():
        try:
            add_identifier(
                actor=request.user,
                patient_id=pk,
                scheme=form.cleaned_data["scheme"].pk,
                issuer=form.cleaned_data.get("issuer") or "",
                system=form.cleaned_data.get("system"),
                value=form.cleaned_data["value"],
                **_confirmation(form),
            )
        except DuplicateIdentifier as exc:
            holders = _holders(request, exc)
            form = IdentifierForm(_offered(data, exc), duplicates=True)
            form.is_valid()
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, f"Identifier added to {patient.number}.")
            return redirect(_detail_url(pk))
    if data is not None:
        patient = _facts_of(pk)  # as the refused save found it
    return _no_store(
        render(
            request,
            "patients/identifier_form.html",
            {
                "page_title": f"Add an identifier to {patient.number}",
                "submit_label": "Add identifier",
                "form": form,
                "patient": patient,
                "unavailable": _add_unavailable(patient),
                "crumbs": _crumbs(patient, "Add an identifier"),
                "cancel_url": _detail_url(pk),
                "holders": holders,
            },
        )
    )


def _add_unavailable(patient):
    """Why no identifier can be added to `patient` now, or "": the patient is inactive, or the
    laboratory has no active patient identifier scheme to add one under."""
    if not patient.is_active:
        return PATIENT_INACTIVE
    if not offered_schemes().exists():
        return NO_SCHEME
    return ""


def _shown_identifier(identifier):
    """What the identifier pages show of an identifier: its scheme, issuer, external system and
    masked value."""
    return {
        "scheme": identifier.scheme.name,
        "issuer": identifier.issuer,
        "system": identifier.system,
        "masked": identifier.masked,
    }


@patient_view
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def identifier_status(request, pk):
    """Deactivate or reactivate an identifier, with a reason. Shows it masked, with its scheme and
    issuer, so it needs the permission as well as the role, and each page drawn is a read of the
    identifier noted as one (core.access, kind "record"; the value itself is revealed only on the
    patient's page)."""
    require_patient_corrector(request.user)
    identifier = get_object_or_404(
        PatientIdentifier.objects.select_related("scheme", "system"), pk=pk
    )
    patient = _facts_of(identifier.patient_id)
    data = request.POST if request.method == "POST" else None
    duplicates = data is not None and bool(data.get("confirm_duplicates_offered"))
    form = StatusForm(
        data, initial={"expected_revision": identifier.revision}, duplicates=duplicates
    )
    activating = not identifier.is_active
    holders = []
    if data is not None and form.is_valid():
        try:
            set_identifier_status(
                actor=request.user,
                identifier_id=pk,
                expected_revision=form.cleaned_data["expected_revision"],
                is_active=activating,
                reason=form.cleaned_data["reason"],
                **_confirmation(form),
            )
        except DuplicateIdentifier as exc:
            holders = _holders(request, exc)
            form = StatusForm(_offered(data, exc), duplicates=True)
            form.is_valid()
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(
                request,
                f"Identifier {'reactivated' if activating else 'deactivated'} on {patient.number}.",
            )
            return redirect(_detail_url(patient.pk))
    elif data is not None:
        _stale(form, _revision_of(PatientIdentifier, pk), IDENTIFIER_CHANGED)
    if data is not None:
        # The page says what the refused save found (another editor's change, say).
        identifier, patient = _identifier_now(identifier)
        activating = not identifier.is_active
    verb = "Reactivate" if activating else "Deactivate"
    access.note(request, AccessKind.RECORD, target=identifier, patient_id=patient.pk)
    return _no_store(
        render(
            request,
            "patients/status_form.html",
            {
                "page_title": f"{verb} an identifier of {patient.number}",
                "submit_label": f"{verb} identifier",
                "form": form,
                "patient": patient,
                "identifier": _shown_identifier(identifier),
                "activating": activating,
                "unavailable": _status_unavailable(identifier, patient, activating),
                "crumbs": _crumbs(patient, f"{verb} identifier"),
                "cancel_url": _detail_url(patient.pk),
                "holders": holders,
            },
        )
    )


def _identifier_now(identifier):
    """`identifier` (its status, revision and scheme's status) and its patient's facts read again:
    what a page drawn after a refused save shows and decides from."""
    identifier.refresh_from_db(fields=["patient_id", "is_active", "revision"])
    identifier.scheme.refresh_from_db(fields=["is_active"])
    return identifier, _facts_of(identifier.patient_id)


def _status_unavailable(identifier, patient, activating):
    """Why `identifier` cannot be reactivated or deactivated now (the service's own refusal), or
    "": the page then says so instead of offering a form that cannot be saved."""
    if activating:
        if not patient.is_active:
            return PATIENT_INACTIVE
        if not identifier.scheme.is_active:
            return SCHEME_RETIRED
        same = PatientIdentifier.objects.filter(
            patient_id=patient.pk,
            scheme_id=identifier.scheme_id,
            system_id=identifier.system_id,
            issuer_key=identifier.issuer_key,
            value_key=identifier.value_key,
            is_active=True,
        ).exclude(pk=identifier.pk)
        if same.exists():  # a correction replaced it with the same identifier, written better
            return ALREADY_HELD
        return ""
    nameless = Patient.objects.filter(pk=patient.pk, family_name="").exists()
    others = PatientIdentifier.objects.filter(patient_id=patient.pk, is_active=True).exclude(
        pk=identifier.pk
    )
    return LAST_IDENTIFIER if nameless and not others.exists() else ""


def _correction_unavailable(identifier, patient):
    """Why `identifier` cannot be corrected now (the service's own refusal), or "": the page then
    says so instead of offering a form that cannot be saved."""
    if not identifier.is_active:
        return CORRECT_ACTIVE
    if not patient.is_active:
        return PATIENT_INACTIVE
    if not identifier.scheme.is_active:
        return SCHEME_RETIRED
    return ""


@patient_view
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def identifier_correct(request, pk):
    """Correct how an active identifier is written, its value, its issuer or the external system it
    comes from, with a reason (patients.services.correct_identifier). Shows it masked, and each
    page drawn is a read noted as one. The value is typed again, never written into the form."""
    require_patient_corrector(request.user)
    identifier = get_object_or_404(
        PatientIdentifier.objects.select_related("scheme", "system"), pk=pk
    )
    patient = _facts_of(identifier.patient_id)
    data = request.POST if request.method == "POST" else None
    duplicates = data is not None and bool(data.get("confirm_duplicates_offered"))
    initial = {
        "expected_revision": identifier.revision,
        "issuer": identifier.issuer,
        "system": identifier.system_id,
    }
    current = {"initial": initial, "current_system": identifier.system_id}
    form = IdentifierCorrectionForm(data, duplicates=duplicates, **current)
    holders = []
    if data is not None and form.is_valid():
        try:
            correct_identifier(
                actor=request.user,
                identifier_id=pk,
                expected_revision=form.cleaned_data["expected_revision"],
                value=form.cleaned_data["value"],
                issuer=form.cleaned_data.get("issuer") or "",
                system=form.cleaned_data.get("system"),
                reason=form.cleaned_data["reason"],
                **_confirmation(form),
            )
        except DuplicateIdentifier as exc:
            holders = _holders(request, exc)
            form = IdentifierCorrectionForm(_offered(data, exc), duplicates=True, **current)
            form.is_valid()
        except ValidationError as exc:
            _errors(form, exc)
        else:
            messages.success(request, f"Identifier corrected on {patient.number}.")
            return redirect(_detail_url(patient.pk))
    elif data is not None:
        _stale(form, _revision_of(PatientIdentifier, pk), IDENTIFIER_CHANGED)
    if data is not None:
        # The page says what the refused save found (another editor replaced it, say).
        identifier, patient = _identifier_now(identifier)
    access.note(request, AccessKind.RECORD, target=identifier, patient_id=patient.pk)
    return _no_store(
        render(
            request,
            "patients/identifier_correct.html",
            {
                "page_title": f"Correct an identifier of {patient.number}",
                "submit_label": "Save correction",
                "form": form,
                "patient": patient,
                "identifier": _shown_identifier(identifier),
                "unavailable": _correction_unavailable(identifier, patient),
                "crumbs": _crumbs(patient, "Correct identifier"),
                "cancel_url": _detail_url(patient.pk),
                "holders": holders,
            },
        )
    )


# --- Possible duplicates and merging -----------------------------------------------------------


def _related_cases(reader, pk):
    """Staff links from the survivor. A closed case displays its original patient number."""
    from cases.selectors import cases_for_patient
    from cases.status import label_of, with_status

    rows = (
        with_status(cases_for_patient(reader, pk))
        .order_by("-pk")
        .values(
            "pk",
            "number",
            "patient_id",
            "patient__number",
            "patient__is_demonstration",
            "is_demonstration",
            "status",
        )
    )
    return [{**row, "status": label_of(row["status"])} for row in rows]


def _duplicate_page(request, actor, can_merge, cleaned, grid):
    if cleaned is None:
        return presented_page_of([], number=1, count=0, per_page=grid.per_page)
    matches = possible_duplicates(
        actor,
        basis=cleaned["basis"],
        page=grid.page_number,
        per_page=grid.per_page,
        descending=grid.sort.startswith("-"),
    )
    groups = []
    for index, group in enumerate(matches, start=matches.start_index()):
        kind = AccessKind.FOUND if group.basis == "identifier" else AccessKind.REVEALED
        kept = next((row for row in group.patients if row.is_active), None)
        rows = []
        for row in group.patients:
            access.note(request, kind, target=Patient(pk=row.pk))
            rows.append(
                {
                    "facts": row,
                    "cell": f"duplicate-{index}-{row.pk}",
                    "merge_url": reverse("patients:merge", query={"keep": kept.pk, "merge": row.pk})
                    if can_merge and kept and row.pk != kept.pk
                    else None,
                }
            )
        groups.append(
            {
                "index": index,
                "why": f"Same identifier: {group.scheme}"
                if group.basis == "identifier"
                else "Same name and date of birth",
                "kept": kept,
                "rows": rows,
            }
        )
    return presented_page_of(
        groups, number=matches.number, count=matches.paginator.count, per_page=grid.per_page
    )


@transaction.non_atomic_requests
@patient_view
@login_required
@require_http_methods(["GET", "HEAD"])
def patient_duplicates(request):
    """Do not read either matching key until the session can reveal patient information."""
    with transaction.atomic():
        actor, refusal = _deciding_reveal(request)
        if refusal is not None:
            return refusal
        if set(request.GET) - {"basis", "page", "sort", "per_page"}:
            return redirect("patients:duplicates")
        can_merge = merging.may_merge(actor)
        return list_response(
            request,
            page_of=lambda cleaned, grid: _duplicate_page(request, actor, can_merge, cleaned, grid),
            columns={"first": "first"},
            default_sort="first",
            form_class=DuplicateFilter,
            inline=("basis",),
            template="patients/patient_duplicates.html",
            title="Possible duplicates",
            extra={"can_merge": can_merge, **menu_reading(request, actor)},
        )


def _merge_chooser(request, actor, kept_id):
    """Patient numbers are submitted only by POST. Redirect with validated internal ids."""
    kept = _facts_of(kept_id) if kept_id is not None else None
    form = MergeChoiceForm(
        request.POST if request.method == "POST" else None,
        initial={"keep_number": kept.number} if kept else None,
    )
    if form.is_bound and form.is_valid():
        first = patient_by_number(actor, form.cleaned_data["keep_number"])
        second = patient_by_number(actor, form.cleaned_data["merge_number"])
        if first is None or second is None:
            form.add_error(
                "keep_number" if first is None else "merge_number",
                "No patient record has that number. Check the patient number.",
            )
        elif first.pk == second.pk:
            form.add_error("merge_number", merging.SAME_RECORD)
        else:
            return redirect(reverse("patients:merge", query={"keep": first.pk, "merge": second.pk}))
    return render(
        request,
        "patients/patient_merge_choose.html",
        {
            "page_title": "Merge two records",
            "crumbs": [("Patients", reverse("patients:list")), ("Merge two records", None)],
            "form": form,
            "cancel_url": _detail_url(kept.pk) if kept else reverse("patients:merges"),
            **menu_reading(request, actor),
        },
    )


def _merge_page(request, actor, kept_id, merged_id, form):
    try:
        shown = merging._comparison(actor, kept_id, merged_id)
    except ValidationError:
        raise Http404("No such pair of patient records.") from None
    kept, merged = shown.kept, shown.merged
    if not shown.refusal:
        evidence = merging._issue(actor, shown)
        if form.is_bound:
            form.data = form.data.copy()
            form.data["evidence"] = evidence
            # A newly displayed comparison requires a fresh check, even after a form error.
            form.data.pop("confirm", None)
            form.data.pop("confirm_others", None)
        else:
            form.initial.update(kept=kept_id, merged=merged_id, evidence=evidence)
        if shown.other_holders:
            form.fields["confirm_others"].required = True
            for other in shown.other_holders:
                access.note(request, AccessKind.FOUND, target=Patient(pk=other.pk))
        else:
            form.fields.pop("confirm_others")
    for row in (kept, merged):
        access.note(request, AccessKind.RECORD, target=Patient(pk=row.pk))
    return render(
        request,
        "patients/patient_merge.html",
        {
            "page_title": "Merge patient records",
            "crumbs": [
                ("Patients", reverse("patients:list")),
                (kept.number, _detail_url(kept_id)),
                ("Merge patient records", None),
            ],
            "kept": kept,
            "merged": merged,
            "case_numbers": shown.moved,
            "linked_cases": shown.linked,
            "other_holders": shown.other_holders,
            "identifiers_moving": shown.moving,
            "identifiers_staying": shown.retired,
            "form": None if shown.refusal else form,
            "refusal": shown.refusal,
            "swap_url": reverse("patients:merge", query={"keep": merged_id, "merge": kept_id}),
            "cancel_url": _detail_url(kept_id),
            **menu_reading(request, actor),
        },
    )


@transaction.non_atomic_requests
@patient_view
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def patient_merge(request):
    """Hold the supervisor's authority and the first-reveal decision for the entire request."""
    with transaction.atomic(), holding(request.user) as actor:
        if actor is None or not merging.may_merge(actor):
            raise PermissionDenied(merging.NOT_ALLOWED)
        if not reveal_confirmation.may_reveal(request):
            return reveal_confirmation_views.ask(request)
        posted = request.method == "POST"
        if (posted and "keep_number" in request.POST) or (
            not posted and "merge" not in request.GET
        ):
            return _merge_chooser(request, actor, whole_number(request.GET.get("keep")))
        kept_id = whole_number(request.POST.get("kept") if posted else request.GET.get("keep"))
        merged_id = whole_number(request.POST.get("merged") if posted else request.GET.get("merge"))
        if not kept_id or not merged_id:
            raise Http404("Choose two patient records.")
        form = MergeForm(request.POST if posted else None)
        if posted and form.is_valid():
            try:
                record = merging.merge_patients(
                    actor=actor,
                    kept_id=kept_id,
                    merged_id=merged_id,
                    reason=form.cleaned_data["reason"],
                    evidence=form.cleaned_data["evidence"],
                    confirm_others=form.cleaned_data["confirm_others"],
                )
            except ValidationError as exc:
                _errors(form, exc)
            else:
                messages.success(
                    request, f"{record.merged_number} merged into {record.kept_number}."
                )
                return redirect(_detail_url(record.kept_id))
        return _merge_page(request, actor, kept_id, merged_id, form)


@transaction.non_atomic_requests
@patient_view
@login_required
@require_http_methods(["GET", "HEAD"])
def patient_merges(request):
    """Attributable merge history by patient and case number, for every staff role."""
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        if set(request.GET) - {"page", "sort", "per_page"}:
            return redirect("patients:merges")
        return list_response(
            request,
            queryset=PatientMerge.objects.values(
                "pk",
                "recorded_at",
                "kept_id",
                "kept_number",
                "merged_id",
                "merged_number",
                "case_numbers",
                "linked_case_numbers",
                "identifiers_moved",
                "identifiers_left",
                "merged_by_name",
                "reason",
                "is_demonstration",
            ),
            columns={"merged": "merged_id", "kept": "kept_id", "recorded": "recorded_at"},
            default_sort="-recorded",
            form_class=SearchFilter,
            template="patients/patient_merges.html",
            title="Merged records",
            extra={"can_merge": merging.may_merge(reader), **menu_reading(request, reader)},
        )
