"""Staff pages for cases: the Cases list, Accession a case (choose the client organization, then the
form for its case and parts), a case's page with its parts, files and history, and Add files. No
portal page shows a case (the client portal shows reports, a later item).

Every staff role reads cases (cases.selectors.readable_cases). Accessioning and client services and
the supervisor accession cases and add files (cases.permissions; cases.services checks again on the
account as it holds it).

Patient information. A case page and the list name the patient by number, with the sex and age the
case copied, for every staff role. Authorized users can reveal the patient name on the case
page and open the patient record for other protected details.
Templates get projections from cases.selectors.
The patient is found by patient number or the exact value of an identifier
(patients.selectors.find_patients); each patient found by an identifier is noted (core.access, kind
"found"), as is each patient a duplicate-identifier notice shows. What is typed to find or record a
patient goes in a POST body only, is never kept as typing, and is hidden from error reports
(handles_patient_information). Opening a case's page is noted (kind "record").

Emergency access (emergency.access). A reveal on a case's page (the clinical age at collection, a
container label; the patient's name is revealed by patients.views.patient_reveal for this case) is
decided in its own transaction after the acting account is held, by
emergency.access.locked_grant: "Can view patient information", or the reader's use of emergency
access in force on this case, held and read again under its lock. A reveal a use gave is noted
marked with it. The page offers the reveals, the use's end and the start of emergency access from
its one reading (emergency.access.page_grant).
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import CharField, Exists, OuterRef, Q
from django.db.models.functions import Cast
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from accounts.acting import holding
from attachments.models import Attachment
from attachments.services import may_withdraw
from core import access, reveal_confirmation, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response, return_list_params
from core.models import AccessKind, AuditEvent
from core.patient_information import handles_patient_information
from patients.ages import Age
from patients.models import Patient
from patients.permissions import NEEDS_PERMISSION, reading_may_see
from patients.selectors import find_patients
from patients.services import DuplicateIdentifier

from . import status
from .actions import case_actions
from .days import laboratory_zone
from .forms import (
    MAX_FORM_PARTS,
    PARTS_PREFIX,
    CaseFilter,
    CaseForm,
    FilesForm,
    Parts,
    StartForm,
    initial_case,
    quiet,
    quiet_formset,
)
from .models import Case, Part, case_label, designator_for
from .permissions import KEEPER_ROLES, can_accession, require_accessioner
from .selectors import (
    case_facts,
    case_references,
    list_rows,
    part_rows,
    present_rows,
    readable_cases,
)
from .services import PartError, accession_receipt, attach_files
from .status import status_expression

CASE_COLUMNS = {
    "number": ("case_type__prefix", "year", "sequence"),
    "received": "received_at",
    "type": "case_type__name",
    "patient": "patient__number",
    "client": "client__name",
    "priority": "priority__position",
    "parts": "part_count",
    "status": "status",
}
# The service's names for what the form calls otherwise.
FORM_FIELDS = {
    "client": None,
    "value": "identifier_value",
    "scheme": "identifier_scheme",
    "issuer": "identifier_issuer",
    "patient": "patient_lookup",
    "received_by_id": "received_by",
}


def _errors(form, exc):
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            if name not in form.fields:
                name = FORM_FIELDS.get(name, name)
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


# --- The list -----------------------------------------------------------------------------------


def _refine(queryset, cleaned):
    """Filters that are not a plain match: the status, and the receipt days in the laboratory's
    zone (a day starts at its midnight there, whatever zone the request runs in)."""
    import datetime

    if cleaned.get("status") == status.OPEN:
        queryset = queryset.alias(case_status=status_expression()).filter(
            case_status__in=status.open_codes()
        )
    elif cleaned.get("status"):
        queryset = queryset.alias(case_status=status_expression()).filter(
            case_status=cleaned["status"]
        )
    if cleaned.get("files") == "none":
        queryset = queryset.filter(~Exists(requisition_files()))
    if cleaned.get("clinician") == "none":
        queryset = queryset.filter(ordering_clinician__isnull=True)
    if cleaned.get("ahead") == "yes":
        from catalog.selectors import ahead_of_default

        queryset = queryset.filter(ahead_of_default("priority"))
    zone = laboratory_zone()
    if cleaned.get("received_from") and cleaned["received_from"] != datetime.date.min:
        start = datetime.datetime.combine(cleaned["received_from"], datetime.time(), tzinfo=zone)
        queryset = queryset.filter(received_at__gte=start)
    if cleaned.get("received_to") and cleaned["received_to"] != datetime.date.max:
        end = datetime.datetime.combine(
            cleaned["received_to"] + datetime.timedelta(days=1), datetime.time(), tzinfo=zone
        )
        queryset = queryset.filter(received_at__lt=end)
    text = (cleaned.get("q") or "").strip()
    if text:
        queryset = queryset.filter(Q(number__icontains=text) | Q(submitter_reference__iexact=text))
    return queryset


@transaction.non_atomic_requests
@login_required
def case_list(request):
    with one_reading():
        reader = reading_account(request)
        return _list(request, reader)


def requisition_files():
    """On Case (OuterRef("pk")): the case's requisition files that are not withdrawn."""
    from attachments.models import Attachment

    return Attachment.objects.filter(
        owner_type="cases.case",
        owner_id=Cast(OuterRef("pk"), CharField()),
        withdrawn_at__isnull=True,
    )


# The list's filters, for the list and for a count of it with the same filters (cases.dashboard).
LIST_FILTERS = {
    "form_class": CaseFilter,
    "search_fields": (),  # in _refine: the case number, or the submitter's reference exactly
    "filter_fields": {"case_type": "case_type", "client": "client", "priority": "priority"},
    "refine": _refine,
}


def _list(request, reader):
    return list_response(
        request,
        queryset=list_rows(reader),
        columns=CASE_COLUMNS,
        default_sort="-received",
        template="cases/case_list.html",
        title="Cases",
        placeholder="Case number or submitter's reference",
        inline=("status", "case_type"),
        more=(
            "client",
            "priority",
            "ahead",
            "received_from",
            "received_to",
            "files",
            "clinician",
        ),
        extra={"can_accession": can_accession(reader), **menu_reading(request, reader)},
        present=present_rows,
        **LIST_FILTERS,
    )


# --- Accessioning -------------------------------------------------------------------------------


def _found_choices(request, text):
    """The patients `text` finds (patients.selectors.find_patients: a patient number, or an
    identifier's exact value) as (id, label) choices, each patient found by an identifier noted.
    Inactive patients are not offered."""
    with one_reading():
        reader = reading_account(request)
        require_accessioner(reader)
        found = find_patients(reader, text)
        active = [row for row in found.patients if row.is_active]
        choices = [(f"{row.pk}.{row.revision}", _label(row)) for row in active]
    return choices, found


def _label(facts):
    parts = [facts.number, facts.sex or "Sex not recorded", facts.age_text]
    if facts.is_demonstration:
        parts.append("demonstration record")
    return " · ".join(parts)


def _holders(request, exc):
    """The patients a duplicate notice names, by number (each noted as found), and the scheme of
    each identifier."""
    patients = {row.pk: row for group in exc.holders.values() for row in group}
    for row in patients.values():
        access.note(request, AccessKind.FOUND, target=Patient(pk=row.pk))
    return [
        {"pk": row.pk, "number": row.number, "is_demonstration": row.is_demonstration}
        for row in patients.values()
    ]


def _offered(data, exc):
    """The posted data drawn again with the "record it anyway" box: the hidden field carries the
    signed token of what this notice shows, and the box is cleared, so the person confirms what
    this page shows."""
    data = data.copy()
    data["confirm_duplicates_offered"] = exc.confirmation
    data.pop("confirm_duplicates", None)
    return data


def _confirmation(form):
    from patients.services import read_confirmation

    token = form.data.get("confirm_duplicates_offered", "")
    if form.cleaned_data.get("confirm_duplicates") and read_confirmation(token) is not None:
        return {"confirm_duplicates": True, "confirmation": token}
    return {}


def _start(request, form):
    return render(
        request,
        "cases/case_start.html",
        {
            "page_title": "Accession a case",
            "form": form,
            "crumbs": [("Cases", reverse("cases:list")), ("Accession a case", None)],
            "cancel_url": reverse("cases:list"),
        },
    )


@handles_patient_information
@require_http_methods(["GET", "POST"])
@login_required
def case_new(request):
    require_accessioner(request.user)
    chosen = request.GET.get("client")
    # A post reads the organization whatever its status: one deactivated since the page was drawn
    # is refused by the service, with what was typed kept.
    start = StartForm(request.GET if chosen else None, any_status=request.method == "POST")
    if not chosen or "change" in request.GET or not start.is_valid():
        return _start(request, start)
    client = start.cleaned_data["client"]
    action = f"{reverse('cases:new')}?{urlencode({'client': client.pk})}"
    holders = []
    found_none = False
    found = None
    if request.method == "POST":
        data = request.POST.copy()
        # Only the selected path decides the case. Switching modes can leave the other
        # path's controls populated, including a radio button from an earlier search.
        if data.get("patient_mode") == "new" and "find_patient" not in data:
            data.pop("patient", None)
        elif data.get("patient_mode") == "existing" and "add_part" not in data:
            for field in CaseForm.PATIENT_FIELDS[3:]:
                data.pop(field, None)
        choices = []
        if data.get("patient_mode") == "existing" or "find_patient" in data:
            query = data.get("patient_lookup", "").strip()
            if len(query) <= CaseForm.base_fields["patient_lookup"].max_length:
                choices, found = _found_choices(request, query)
        if "find_patient" in data or "add_part" in data:
            data = data.copy()
            if "find_patient" in data:
                found_none = not choices
                data["patient_mode"] = "existing"
                data.pop("patient", None)
                if len(choices) == 1 and not found.more:
                    data["patient"] = choices[0][0]
            else:
                total = Parts(data, prefix=PARTS_PREFIX).total_form_count()
                if 0 <= total < MAX_FORM_PARTS:
                    data[f"{PARTS_PREFIX}-TOTAL_FORMS"] = str(total + 1)
                    data[f"{PARTS_PREFIX}-{total}-containers"] = "1"
            form = quiet(CaseForm(data, request.FILES, client=client, found=choices))
            formset = quiet_formset(Parts(data, prefix=PARTS_PREFIX))
        else:
            form = CaseForm(data, request.FILES, client=client, found=choices)
            formset = Parts(data, prefix=PARTS_PREFIX)
            case_valid = form.is_valid()
            parts_valid = formset.is_valid()
            if case_valid and parts_valid:
                rows = [row for row in formset.forms if row.has_changed()]
                try:
                    case, created = accession_receipt(
                        actor=request.user,
                        client=client.pk,
                        case_type=form.cleaned_data["case_type"].pk,
                        parts=[row.row() for row in rows],
                        submission_id=form.cleaned_data["submission_id"],
                        files=form.cleaned_data.get("files") or [],
                        **form.patient_choice(),
                        **_confirmation(form),
                        **form.details(),
                    )
                except DuplicateIdentifier as exc:
                    holders = _holders(request, exc)
                    data = _offered(data, exc)
                    form = CaseForm(data, request.FILES, client=client, found=choices)
                    formset = Parts(data, prefix=PARTS_PREFIX)
                    form.is_valid()  # cleaned again; the notice above the form says why it waits
                    formset.is_valid()
                    if request.FILES:
                        form.add_error(
                            "files",
                            "Choose the files again: a browser cannot keep them after a refusal.",
                        )
                except PartError as exc:
                    _errors(rows[exc.index], exc.error)
                except ValidationError as exc:
                    _errors(form, exc)
                else:
                    count = len(rows)
                    label = str(case)
                    if created:
                        noun = "part" if count == 1 else "parts"
                        messages.success(request, f"Case {label} accessioned with {count} {noun}.")
                    else:
                        messages.info(request, f"This form was already saved as case {label}.")
                    return redirect("cases:detail", pk=case.pk)
    else:
        form = CaseForm(initial=initial_case(request.user), client=client)
        formset = Parts(prefix=PARTS_PREFIX)
    if found is not None:
        for row in found.by_identifier:
            if row.is_active:
                access.note(request, AccessKind.FOUND, target=Patient(pk=row.pk))
    for position, part_form in enumerate(formset, start=1):
        part_form.designator = designator_for(position)
    return render(
        request,
        "cases/case_form.html",
        {
            "page_title": "Accession a case",
            "submit_label": "Accession case",
            "form": form,
            "formset": formset,
            "client": client,
            "action": action,
            "holders": holders,
            "found_none": found_none,
            "more_patients": found.more if found else False,
            "start_url": f"{reverse('cases:new')}?{urlencode({'client': client.pk})}&change=1",
            "can_add_part": len(formset.forms) < MAX_FORM_PARTS,
            "reselect_files": bool(request.FILES),
            "crumbs": [("Cases", reverse("cases:list")), ("Accession a case", None)],
            "cancel_url": reverse("cases:list"),
        },
    )


# --- A case's page ------------------------------------------------------------------------------


def _history(case_pk, parts):
    """The case's history: its own events, its parts' and its files', oldest first."""
    part_labels = {str(part.pk): part.designator for part in parts}
    file_ids = [
        str(pk)
        for pk in Attachment.objects.filter(
            owner_type="cases.case", owner_id=str(case_pk)
        ).values_list("pk", flat=True)
    ]
    events = (
        (
            AuditEvent.objects.filter(object_type="cases.case", object_id=str(case_pk))
            | AuditEvent.objects.filter(object_type="cases.part", object_id__in=list(part_labels))
            | AuditEvent.objects.filter(
                object_type="attachments.attachment", object_id__in=file_ids
            )
        )
        .select_related("actor")
        .order_by("occurred_at", "pk")
    )
    history = []
    for event in events:
        if event.object_type == "cases.part":
            title = f"Part {part_labels.get(event.object_id, '')} recorded"
        elif event.object_type == "attachments.attachment":
            title = {
                "attachment.added": "File added",
                "attachment.withdrawn": "File withdrawn",
            }.get(event.action, "File changed")
        elif event.action == "case.accessioned":
            title = "Case accessioned"
        else:
            title = event.action.replace(".", " ").replace("_", " ").capitalize()
        actor = event.actor
        history.append(
            {
                "title": title,
                "occurred_at": event.occurred_at,
                "actor": actor,
                "reason": event.reason,
            }
        )
    return history


def _files(case_pk):
    """The case's files as its page lists them: numbered, with type, size and when they were
    added. Never the file's name, which may carry a person's name."""
    rows = []
    for index, file in enumerate(
        Attachment.objects.filter(owner_type="cases.case", owner_id=str(case_pk))
        .select_related("uploaded_by")
        .order_by("uploaded_at", "pk"),
        start=1,
    ):
        rows.append(
            {
                "pk": file.pk,
                "label": f"File {index}",
                "content_type": file.content_type,
                "size": file.size,
                "uploaded_at": file.uploaded_at,
                "withdrawn": file.withdrawn_at is not None,
            }
        )
    return rows


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def case_detail(request, pk):
    from emergency import access as emergency

    # One reading for the access check and the whole page: facts, parts, files and history agree.
    with one_reading():
        reader = reading_account(request)
        facts = case_facts(reader, pk)
        if facts is None:
            raise Http404("No such case.")
        roles = menu_reading(request, reader)
        parts = part_rows(reader, pk)
        reading = {"roles": roles["user_roles"], "capabilities": roles["user_capabilities"]}
        viewer = reading_may_see(reading["roles"], reading["capabilities"])
        grant = emergency.page_grant(reader, pk, viewer=viewer, **reading)
        context = {
            "page_title": facts.number,
            "list_url": reverse("cases:list", query=return_list_params(request, CaseFilter)),
            "case": facts,
            "case_actions": case_actions(reader, facts),
            "parts": parts,
            "files": _files(pk),
            # Reveals are offered by the capability or by a use of emergency access in force.
            "viewer": grant is not None,
            # The reader's own use still open on this case, whatever now lets it read: its owner
            # can always end it (and is told when it gives nothing, or the capability decides).
            "emergency_use": emergency.use_in_force(reader, pk),
            "emergency_gives": emergency.use_of(grant) is not None,
            # The name is revealed by the patient's own reveal, decided for this case.
            "patient_name_url": reverse("patients:reveal", args=[facts.patient_pk, "name"])
            + f"?case={pk}",
            "emergency_offer": grant is None and emergency.reading_is_eligible(reader, **reading),
            "can_withdraw": may_withdraw(reader),
            "can_accession": bool(roles["user_roles"].intersection(KEEPER_ROLES)),
            "history": _history(pk, parts),
            **roles,
        }
    access.note(request, AccessKind.RECORD, target=Case(pk=pk))
    return render(request, "cases/case_detail.html", context)


@handles_patient_information
@require_http_methods(["GET", "POST"])
@login_required
def case_files(request, pk):
    require_accessioner(request.user)
    facts = get_object_or_404(case_references(request.user), pk=pk)
    label = case_label(facts.number, facts.is_demonstration)
    record_url = reverse("cases:detail", kwargs={"pk": pk})
    form = FilesForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            added = attach_files(actor=request.user, case_id=pk, files=form.cleaned_data["files"])
        except ValidationError as exc:
            _errors(form, exc)
        else:
            count = len(added)
            messages.success(request, f"{count} file{'s' * (count != 1)} added to case {label}.")
            return redirect(record_url)
    return render(
        request,
        "cases/case_files.html",
        {
            "page_title": f"Add files to {label}",
            "submit_label": "Add files",
            "form": form,
            "crumbs": [
                ("Cases", reverse("cases:list")),
                (label, record_url),
                ("Add files", None),
            ],
            "cancel_url": record_url,
        },
    )


def _reveal_grant(request, reader, pk):
    """Inside a reveal's transaction, with the acting account held (`reader`): the use of
    emergency access that lets it reveal the patient information of case `pk`, as its decision gave
    it, None when "Can view patient information" does (emergency.access.locked_grant), or
    PermissionDenied. Refused before
    the case is looked up, so a reader without a grant learns nothing more; then a case it may not
    open is a 404."""
    from emergency import access as emergency

    if reader is None:
        raise PermissionDenied(NEEDS_PERMISSION)
    grant = emergency.locked_grant(reader, pk)
    if grant is None:
        raise PermissionDenied(NEEDS_PERMISSION)
    if not readable_cases(reader).filter(pk=pk).exists():
        raise Http404("No such case.")
    return emergency.use_of(grant)


@handles_patient_information
@never_cache
@login_required
@require_POST
def collection_age(request, pk):
    """Reveal only the frozen clinical age on this case, with a read noted against its patient."""
    with transaction.atomic(), holding(request.user) as reader:
        use = _reveal_grant(request, reader, pk)
        cases = readable_cases(reader)
        if not reveal_confirmation.may_reveal(request):
            return reveal_confirmation_views.ask(request)
        row = get_object_or_404(
            cases.filter(age_range_upper_years__isnull=False).values(
                "patient_id", "number", "is_demonstration", "age_value", "age_unit", "age_estimated"
            ),
            pk=pk,
        )
        if row["age_value"] is None:
            answer = "Clinical age unavailable. Check the collection date and the patient record."
        else:
            answer = str(Age(row["age_value"], row["age_unit"], row["age_estimated"]))
        # Inside the transaction: a read a use gave is recorded while the use is held.
        access.note_read(
            request, AccessKind.REVEALED, target=Patient(pk=row["patient_id"]), emergency_use=use
        )
        context = {"lines": [answer]}
        if request.headers.get("HX-Request"):
            return render(request, "patients/_revealed.html", context)
        number = case_label(row["number"], row["is_demonstration"])
        return render(
            request,
            "cases/collection_age.html",
            {
                **context,
                "number": number,
                "back": reverse("cases:detail", args=[pk]),
                "page_title": f"Age at collection · {number}",
            },
        )


@handles_patient_information
@login_required
@require_POST
def container_label(request, pk, part_pk):
    with transaction.atomic(), holding(request.user) as reader:
        if reader is None:
            raise Http404
        use = _reveal_grant(request, reader, pk)
        case = get_object_or_404(case_references(reader), pk=pk)
        parts = Part.objects.filter(case_id=case.pk)
        if not parts.filter(pk=part_pk).exists():
            raise Http404
        if not reveal_confirmation.may_reveal(request):
            return reveal_confirmation_views.ask(request)
        part = get_object_or_404(parts.only("container_label", "designator"), pk=part_pk)
        access.note_read(request, AccessKind.REVEALED, target=part, emergency_use=use)
        back = reverse("cases:detail", args=[pk])
        part_label = f"{case.number}-{part.designator}"
        mark = " (demonstration)" if case.is_demonstration else ""
        return render(
            request,
            "cases/container_label.html",
            {
                "page_title": f"Container label · {part_label}{mark}",
                "part_label": part_label,
                "demonstration_mark": mark,
                "value": part.container_label,
                "back": back,
                "number": case.number + mark,
            },
        )
