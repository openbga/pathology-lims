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

from collections.abc import Mapping

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.db.models import CharField, Exists, F, OuterRef, Q
from django.db.models.functions import Cast
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from accounts.acting import holding
from attachments.models import Attachment
from attachments.services import may_withdraw
from catalog.models import CaseKind
from catalog.selectors import offered_case_types
from clients.models import Clinician
from consultations import accession as outside
from consultations.forms import (
    GROUPS_PREFIX,
    ITEMS_PREFIX,
    ConsultationCaseForm,
    ReferringStartForm,
)
from consultations.presentation import case_panel as outside_panel
from consultations.services import ItemError
from core import access, reveal_confirmation, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lab_profile_views import menu_reading
from core.lists import list_response, return_list_params
from core.models import AccessKind, AuditEvent
from core.patient_information import handles_patient_information, may_view
from cytology.gynecology_forms import OTHER_HISTORY_PREFIX, OtherHistory
from external_systems.selectors import cases_identified_by
from intraoperative.selectors import summary_in_reading as intraoperative_summary
from labels.permissions import can_print
from outages.forms import receipt_intake
from patients.ages import Age
from patients.models import Patient
from patients.permissions import NEEDS_PERMISSION, reading_may_see
from patients.selectors import find_patients, offered_patient, patient_by_number
from patients.services import DuplicateIdentifier
from portal_orders.accession import on_file, order_of
from portal_orders.intake_forms import (
    OrderIntakeForm,
    OrderParts,
    initial_from,
    new_patient_from,
    parts_from,
)
from reports.call_selectors import can_log
from reports.calls import ACTIONS as CALL_ACTIONS
from requisitions.forms import IntakeForm
from requisitions.selectors import offered_reasons, part_statuses
from requisitions.views import case_follow_up

from . import corrections, status, turnaround
from .actions import case_actions, case_panels
from .days import laboratory_zone
from .forms import (
    MAX_FORM_PARTS,
    PARTS_PREFIX,
    CancelForm,
    CaseCorrectionForm,
    CaseFilter,
    CaseForm,
    FilesForm,
    MoveFindForm,
    MoveForm,
    PartCorrectionForm,
    Parts,
    SpecimenCorrectionForm,
    Specimens,
    StartForm,
    drawn_as_specimens,
    gynecology_values,
    initial_case,
    initial_correction,
    initial_part,
    initial_specimen,
    quiet,
    quiet_formset,
)
from .models import (
    Case,
    CaseCorrection,
    CorrectionKind,
    Laterality,
    Part,
    ReceivedVia,
    case_label,
    designator_for,
)
from .permissions import KEEPER_ROLES, can_accession, require_accessioner
from .selectors import (
    case_facts,
    case_records,
    case_references,
    list_rows,
    open_cases,
    part_rows,
    present_rows,
    readable_cases,
)
from .services import PartError, accession_receipt, attach_files
from .status import CANCELLED, is_closed, label_of, status_expression, with_status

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
    "system": "identifier_system",
    "patient": "patient_lookup",
    "received_by_id": "received_by",
    "reason_id": "deficiency_reason",
    "part_sequence": "deficiency_part",
    "note": "deficiency_note",
    "holding": "deficiency_kind",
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
        # Open work: every case but one at a closed stage, by the stages' own registered condition
        # (cases.selectors.open_cases).
        queryset = queryset.exclude(status.closed())
    elif cleaned.get("status"):
        queryset = queryset.alias(case_status=status_expression()).filter(
            case_status=cleaned["status"]
        )
    if cleaned.get("files") == "none":
        # A case accessioned from a portal order has that order's requisition on file.
        queryset = queryset.filter(~Exists(requisition_files()), ~Exists(on_file()))
    if cleaned.get("clinician") == "none":
        queryset = queryset.filter(ordering_clinician__isnull=True)
    if cleaned.get("bill_to") == "none":
        from billing.selectors import with_bill_to

        queryset = queryset.filter(~Exists(with_bill_to()))
    if cleaned.get("charge_line") == "late":
        from django.utils import timezone

        from billing.selectors import signed_before, signed_cutoff, with_charge

        cutoff = signed_cutoff(timezone.now())
        queryset = queryset.filter(signed_before(cutoff)).filter(~Exists(with_charge()))
    if cleaned.get("ahead") == "yes":
        from catalog.selectors import ahead_of_default

        queryset = queryset.filter(ahead_of_default("priority"))
    if cleaned.get("due"):
        queryset = turnaround.narrow(queryset, cleaned["due"])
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
        queryset = queryset.filter(
            Q(number__icontains=text)
            | Q(submitter_reference__iexact=text)
            | Q(pk__in=cases_identified_by(text))
        )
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
# The Add files page of a closed case (cases.apps: a closed case takes no file and gives none up).
CLOSED_FILES = "This case is closed: it is {status}, so it takes no more files."

LIST_FILTERS = {
    "form_class": CaseFilter,
    # In _refine: part of the case number, or the whole submitter's reference or identifier from
    # another system.
    "search_fields": (),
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
        placeholder="Case, reference or other system number",
        inline=("status", "case_type"),
        more=(
            "client",
            "priority",
            "ahead",
            "received_from",
            "received_to",
            "files",
            "clinician",
            "bill_to",
            "charge_line",
            "due",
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


def _start(request, form, *, address, crumbs, cancel_url, receipt=None, referring=False):
    return render(
        request,
        "cases/case_start.html",
        {
            "page_title": "Accession a case",
            "form": form,
            "referring": referring,
            "referring_start_url": f"{address}?{urlencode({'referring': '1'})}",
            "receipt": receipt,
            "crumbs": [*crumbs, ("Accession a case", None)],
            "cancel_url": cancel_url,
        },
    )


def _other_history(data=None):
    if data is not None and not any(key.startswith(f"{OTHER_HISTORY_PREFIX}-") for key in data):
        data = None
    return OtherHistory(data, prefix=OTHER_HISTORY_PREFIX)


@handles_patient_information
@require_http_methods(["GET", "POST"])
@login_required
def case_new(request):
    require_accessioner(request.user)
    return accession_start(
        request,
        address=reverse("cases:new"),
        crumbs=[("Cases", reverse("cases:list"))],
        cancel_url=reverse("cases:list"),
    )


def accession_start(request, *, address, crumbs, cancel_url, receipt=None):
    """Choose the organization, then its accessioning form, both at `address`, for a reader the
    caller let in. `receipt`: the paper receipt the case is accessioned from (outages.views)."""
    step = {"address": address, "crumbs": crumbs, "cancel_url": cancel_url, "receipt": receipt}
    chosen = request.GET.get("client")
    if request.method == "GET" and not chosen and request.GET.get("referring") == "1":
        return _start(request, ReferringStartForm(user=request.user), referring=True, **step)
    # A post reads the organization whatever its status: one deactivated since the page was drawn
    # is refused by the service, with what was typed kept.
    start = StartForm(request.GET if chosen else None, any_status=request.method == "POST")
    if not chosen or "change" in request.GET or not start.is_valid():
        return _start(request, start, **step)
    client = start.cleaned_data["client"]
    action = f"{address}?{urlencode({'client': client.pk})}"
    return accession_page(
        request,
        client,
        action=action,
        crumbs=crumbs,
        cancel_url=cancel_url,
        start_url=f"{action}&change=1",
        receipt=receipt,
    )


def accession_page(
    request, client, *, action, crumbs, cancel_url, start_url="", order=None, receipt=None
):
    """The accessioning form of organization `client`, for a reader its caller let in: posted to
    `action`. With `order` (a portal_orders.models.PortalOrder the reader may see in full) the page
    starts from what the practice wrote, shows it beside each patient found, and asks for the
    comparison before it saves (portal_orders.views.accession). With `receipt` (an
    outages.models.PaperReceipt) the case takes its receiver and receipt time from the paper log
    and the receipt is matched to it (outages.accession)."""
    reasons = list(offered_reasons(request.user))
    holders = []
    found_none = False
    found = None
    added_history = None
    outside_rows = outside_items = review = outside_focus = None
    # The case types whose material takes fields of its own, with their kind. A portal order is a
    # surgical pathology request: it offers no other kind of case.
    own_fields = dict(
        offered_case_types()
        .filter(kind__in=(CaseKind.CONSULTATION, CaseKind.CLINICAL))
        .values_list("pk", "kind")
        if order is None
        else ()
    )
    wanted = own_fields.get(whole_number(request.POST.get("case_type")))
    drawn = None
    if order is None and f"{GROUPS_PREFIX}-TOTAL_FORMS" in request.POST:
        drawn = CaseKind.CONSULTATION
    elif order is None and drawn_as_specimens(request.POST):
        drawn = CaseKind.CLINICAL
    drawn_outside = drawn == CaseKind.CONSULTATION
    switching = request.method == "POST" and wanted != drawn
    switch_blocked = (
        switching
        and "discard_case_type_fields" not in request.POST
        and outside.has_branch_entries(request.POST, drawn_outside)
    )
    fields_for = drawn if switch_blocked else wanted
    is_outside = fields_for == CaseKind.CONSULTATION
    is_clinical = fields_for == CaseKind.CLINICAL
    form_class = ConsultationCaseForm if is_outside else IntakeForm
    part_set = Specimens if is_clinical else Parts
    if order is not None:
        form_class, part_set = OrderIntakeForm, OrderParts
    if receipt is not None:
        form_class = receipt_intake(form_class, receipt)
    intake_args = {"user": request.user} if is_outside else {}
    if request.method == "POST":
        data = request.POST.copy()
        redraw = switching or any(
            action in data
            for action in (
                "find_patient",
                "add_part",
                "show_case_type_fields",
                "add_history",
                "show_referrers",
                "add_outside_group",
                "remove_outside_group",
                "add_outside_item",
            )
        )
        # Only the selected path decides the case. Switching modes can leave the other
        # path's controls populated, including a radio button from an earlier search.
        if data.get("patient_mode") == "new" and "find_patient" not in data:
            data.pop("patient", None)
        elif data.get("patient_mode") == "existing" and not (redraw and "find_patient" not in data):
            for field in CaseForm.PATIENT_FIELDS[3:]:
                data.pop(field, None)
            if order is not None:
                # Offered again if the person then records a new patient.
                for field, value in new_patient_from(order).items():
                    data[field] = value
        choices = []
        if data.get("patient_mode") == "existing" or "find_patient" in data:
            query = data.get("patient_lookup", "").strip()
            if len(query) <= CaseForm.base_fields["patient_lookup"].max_length:
                choices, found = _found_choices(request, query)
        if is_outside:
            if redraw:
                outside_focus = outside.redraw_rows(data)
            outside_data = data if drawn_outside else None
            formset, outside_items = outside.formsets(outside_data, quietly=redraw)
        if redraw:
            if "find_patient" in data:
                found_none = not choices
                data["patient_mode"] = "existing"
                data.pop("patient", None)
                data.pop("compared", None)  # a new comparison needs its own check
                if len(choices) == 1 and not found.more:
                    data["patient"] = choices[0][0]
            elif "add_part" in data and not is_outside:
                total = part_set(data, prefix=PARTS_PREFIX).total_form_count()
                if 0 <= total < MAX_FORM_PARTS:
                    data[f"{PARTS_PREFIX}-TOTAL_FORMS"] = str(total + 1)
                    data[f"{PARTS_PREFIX}-{total}-containers"] = "1"
            elif "add_history" in data:
                total = _other_history(data).total_form_count()
                if 0 <= total < OtherHistory.max_num:
                    added_history = total
                    data[f"{OTHER_HISTORY_PREFIX}-TOTAL_FORMS"] = str(total + 1)
                    data.setdefault(f"{OTHER_HISTORY_PREFIX}-INITIAL_FORMS", "0")
            other_history = quiet_formset(_other_history(data))
            if not is_outside:
                kept = fields_for == drawn and f"{PARTS_PREFIX}-TOTAL_FORMS" in data
                part_data = data if kept else None
                formset = quiet_formset(part_set(part_data, prefix=PARTS_PREFIX))
            form = quiet(
                form_class(
                    data,
                    request.FILES,
                    client=client,
                    found=choices,
                    reasons=reasons,
                    part_count=formset.total_form_count(),
                    **intake_args,
                )
            )
        else:
            if not is_outside:
                formset = part_set(data, prefix=PARTS_PREFIX)
            form_args = {
                "client": client,
                "found": choices,
                "reasons": reasons,
                "part_count": formset.total_form_count(),
                **intake_args,
            }
            form = form_class(data, request.FILES, **form_args)
            other_history = _other_history(data)
            other_valid = not other_history.is_bound or other_history.is_valid()
            form.is_valid()
            formset.is_valid()
            rows = (
                list(formset.forms)
                if is_outside
                else [row for row in formset.forms if row.has_changed()]
            )
            gynecology = gynecology_values(
                form, [] if is_outside or is_clinical else rows, other_history
            )
            if not is_outside and f"{ITEMS_PREFIX}-TOTAL_FORMS" in data:
                form.add_error("case_type", "Select Show fields for case type before saving.")
            if not other_valid:
                if not form.errors:
                    first = next(
                        (field for row in other_history for field in row if field.errors), None
                    )
                    if first is not None:
                        first.field.widget.attrs["autofocus"] = True
                form.add_error(None, "Check the history fields below.")
            consultation = None
            if is_outside:
                outside_rows, consultation, review = outside.values(
                    request.user, form, formset, outside_items, _errors
                )
            if (
                form.is_valid()
                and formset.is_valid()
                and other_valid
                and (not is_outside or consultation)
            ):
                try:
                    case, created = accession_receipt(
                        actor=request.user,
                        client=client.pk,
                        case_type=form.cleaned_data["case_type"].pk,
                        parts=outside_rows if is_outside else [row.row() for row in rows],
                        consultation=consultation,
                        submission_id=form.cleaned_data["submission_id"],
                        gynecology=gynecology,
                        expected_gynecologic=(
                            form.cleaned_data["case_type"].kind == CaseKind.GYN_CYTOLOGY
                        ),
                        portal_order=order.pk if order is not None else None,
                        paper_receipt=receipt.pk if receipt is not None else None,
                        files=form.cleaned_data.get("files") or [],
                        **form.patient_choice(),
                        **_confirmation(form),
                        **form.details(),
                    )
                except DuplicateIdentifier as exc:
                    holders = _holders(request, exc)
                    data = _offered(data, exc)
                    form = form_class(data, request.FILES, **form_args)
                    if not is_outside:
                        formset = part_set(data, prefix=PARTS_PREFIX)
                    form.is_valid()  # cleaned again; the notice above the form says why it waits
                    formset.is_valid()
                    if request.FILES:
                        form.add_error(
                            "files",
                            "Choose the files again: a browser cannot keep them after a refusal.",
                        )
                except PartError as exc:
                    _errors(rows[exc.index], exc.error)
                except ItemError as exc:
                    outside.item_error(outside_items, exc, _errors)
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
        formset = part_set(prefix=PARTS_PREFIX)
        initial = initial_case(request.user)
        if order is not None:
            formset = quiet_formset(part_set(parts_from(order), prefix=PARTS_PREFIX))
            initial |= initial_from(order)
        other_history = _other_history()
        form = form_class(
            initial=initial,
            client=client,
            reasons=reasons,
            part_count=formset.total_form_count(),
        )
    if found is not None:
        for row in found.by_identifier:
            if row.is_active:
                access.note(request, AccessKind.FOUND, target=Patient(pk=row.pk))
    if order is not None:
        access.note(request, AccessKind.REVEALED, target=order)
    for position, part_form in enumerate(formset, start=1):
        part_form.designator = designator_for(position)
    if added_history is not None:
        other_history.forms[added_history].fields["label"].widget.attrs["autofocus"] = True
    if is_outside and "show_referrers" in request.POST:
        outside.add_focus(form, "ordering_clinician")
    form.show_gynecology_choices()
    show_gynecology = (
        form.gynecology_selected
        or form.has_gynecology_answers
        or other_history.has_changed()
        or other_history.total_error_count()
        or (fields_for is None and any(row["preparation"].value() for row in formset))
    )
    return render(
        request,
        "cases/case_form.html",
        {
            "page_title": "Accession a case",
            "submit_label": "Review outside receipt"
            if is_outside and review is None
            else "Accession case",
            "outside_review": review,
            "outside_receipt": is_outside,
            "switch_blocked": switch_blocked,
            "has_types_with_own_fields": bool(own_fields),
            **(outside.draw(formset, outside_items, outside_focus) if is_outside else {}),
            "form": form,
            "formset": formset,
            "other_history": other_history,
            "can_add_history": other_history.total_form_count() < OtherHistory.max_num,
            "show_gynecology": show_gynecology,
            "client": client,
            "order": order,
            "receipt": receipt,
            "not_carried_over": form.not_carried_over(order) if order is not None else [],
            "compared_patients": [row for row in found.patients if row.is_active]
            if order is not None and found is not None
            else [],
            "action": action,
            "holders": holders,
            "found_none": found_none,
            "more_patients": found.more if found else False,
            "start_url": start_url,
            "can_add_part": len(formset.forms) < MAX_FORM_PARTS,
            "has_deficiency_reasons": bool(reasons),
            "reselect_files": bool(request.FILES),
            "crumbs": [*crumbs, ("Accession a case", None)],
            "cancel_url": cancel_url,
        },
    )


# --- A case's page ------------------------------------------------------------------------------


# Change events a correction also records: the history shows the correction (CaseCorrection)
# instead, with what it changed, so each correction appears once.
CORRECTION_ACTIONS = frozenset(("case.corrected", "part.corrected", "case.cancelled", "case.moved"))


def _history(case_pk, parts):
    """The case's history: its own events, its parts' and its files', and its corrections, oldest
    first."""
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
        .exclude(action__in=CORRECTION_ACTIONS)
        .exclude(action__in=CALL_ACTIONS.values())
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
    history.extend(_corrections(case_pk, parts))
    # By time, a correction after the case's events of the same time, corrections by their place
    # in the history (a correction's time is read after the case's lock and never before the case's
    # last event: cases.corrections._next_in_history).
    history.sort(key=lambda item: (item["occurred_at"], item.get("order", (0, 0))))
    return history


def _clinician_names(ids):
    """The current display names of the clinicians `ids` (a correction keeps a clinician by id
    only, never a name)."""
    names = {}
    for row in Clinician.objects.filter(pk__in=ids).values(
        "pk", "given_names", "family_name", "credentials"
    ):
        name = " ".join(part for part in (row["given_names"], row["family_name"]) if part)
        if name and row["credentials"]:
            name = f"{name}, {row['credentials']}"
        names[row["pk"]] = name
    return names


def _instant_text(value):
    import datetime

    if not value:
        return ""
    try:
        moment = datetime.datetime.fromisoformat(value)
    except TypeError, ValueError:
        return str(value)
    return timezone.localtime(moment, laboratory_zone()).strftime("%Y-%m-%d %H:%M")


def _time_text(value):
    return str(value)[:5] if value else ""


def _shown_value(key, values, clinicians):
    """One value of a correction's details as the history shows it: a record by the name it had
    then (a clinician by its current name), a date or time as the laboratory reads it."""
    value = values.get(key)
    if key in ("site", "priority", "procedure", "fixative", "specimen_type", "received_by"):
        return values.get(f"{key}_name") or "" if value else ""
    if key == "ordering_clinician":
        return clinicians.get(value, "") if value else ""
    if key == "laterality":
        return values.get("laterality_name") or (Laterality(value).label if value else "")
    if key == "received_via":
        return ReceivedVia(value).label if value in ReceivedVia.values else (value or "")
    if key in ("received_at", "removed_at", "fixed_at"):
        return _instant_text(value)
    if key == "collected_time":
        return _time_text(value)
    return "" if value is None else str(value)


def _corrections(case_pk, parts):
    """The case's corrections as history items: the kind, the reason and each changed field
    (before and after). A part's container label is said to have changed, never what it held; a
    move names both patients by number."""
    designators = {part.pk: part.designator for part in parts}
    records = list(
        CaseCorrection.objects.filter(case_id=case_pk)
        .defer("previous_container_label", "previous_age_value", "previous_age_unit")
        .select_related("recorded_by")
        .order_by("sequence")
    )
    clinician_ids = {
        values.get("ordering_clinician")
        for record in records
        for values in (record.before, record.after)
        if values.get("ordering_clinician")
    }
    clinicians = _clinician_names(clinician_ids) if clinician_ids else {}
    items = []
    for record in records:
        labels = (
            corrections.PART_LABELS
            if record.kind == CorrectionKind.PART
            else (corrections.CASE_LABELS)
        )
        changes = []
        label_changed = False
        for key in record.fields:
            if key == "container_label":
                label_changed = True
                continue
            if key not in labels:
                continue
            changes.append(
                (
                    labels[key],
                    _shown_value(key, record.before, clinicians),
                    _shown_value(key, record.after, clinicians),
                )
            )
        title = CorrectionKind(record.kind).label
        if record.kind == CorrectionKind.PART:
            title = f"{title}: part {designators.get(record.part_id, '')}"
        items.append(
            {
                "title": title,
                "occurred_at": record.recorded_at,
                # After the case's own events at the same time, in the order of its history.
                "order": (1, record.sequence),
                "actor": record.recorded_by,
                "reason": record.reason,
                "changes": changes,
                "detail": "Container label changed" if label_changed else "",
            }
        )
    return items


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
@handles_patient_information
@login_required
def case_detail(request, pk):
    from emergency import access as emergency

    # One reading for the access check and the whole page: facts, parts, files and history agree.
    # A cancelled case's page opens too (records=True), with its notice and no action but reading.
    with one_reading():
        reader = reading_account(request)
        facts = case_facts(reader, pk, records=True, clinical=True)
        if facts is None:
            raise Http404("No such case.")
        roles = menu_reading(request, reader)
        parts = part_rows(reader, pk, records=True)
        cancelled = facts.status == CANCELLED
        # A closed case (cancelled, signed out) takes no file, correction or move (cases.status).
        closed_case = is_closed(facts.status)
        keeper = not closed_case and bool(roles["user_roles"].intersection(KEEPER_ROLES))
        reading = {"roles": roles["user_roles"], "capabilities": roles["user_capabilities"]}
        viewer = reading_may_see(reading["roles"], reading["capabilities"])
        grant = emergency.page_grant(reader, pk, viewer=viewer, **reading)
        requisition_parts = part_statuses(reader, pk)
        requisition_held = not cancelled and any(
            part.holding and not part.rejected for part in requisition_parts.values()
        )
        intake = case_follow_up(reader, facts, patient_viewer=viewer)
        part_issues = [
            (part.designator, "Rejected" if part.rejected else "On requisition hold")
            for part in requisition_parts.values()
            if part.rejected or (part.holding and not cancelled)
        ]
        toc = [
            ("requisition-heading", "Requisition"),
            ("receipt-heading", "Receipt"),
            ("clinical-information-heading", "Clinical information"),
            ("specimen-parts-heading", "Specimen parts"),
            ("requisition-deficiencies", "Requisition deficiencies"),
        ]
        if intake:
            toc.append(("oral-request", "Oral request"))
        consultation = outside_panel(reader, facts, requisition_parts)
        if consultation:
            toc.append(("outside-consultation-heading", "Outside consultation"))
        extra_panels = case_panels(reader, facts)
        for extra in extra_panels:
            panel = extra["panel"]
            if isinstance(panel, Mapping) and (item := panel.get("toc")):
                toc.append(item)
        toc.extend(
            (("requisition-files-heading", "Requisition files"), ("history-heading", "History"))
        )
        context = {
            "page_title": facts.number,
            "specimen_parts": [(part, requisition_parts.get(part.pk)) for part in parts],
            "requisition_held": requisition_held,
            "requisition_part_issues": part_issues,
            "toc": toc,
            **intake,
            "list_url": reverse("cases:list", query=return_list_params(request, CaseFilter)),
            "case": facts,
            "cancelled": cancelled,
            "case_actions": case_actions(reader, facts),
            "can_read_calls": can_log(reader, clinical=facts.clinical_workflow),
            "case_panels": extra_panels,
            "consultation": consultation,
            "intraoperative": intraoperative_summary(
                reader, facts, roles["user_roles"], requisition_parts
            )
            if facts.case_kind == CaseKind.SURGICAL and not consultation
            else None,
            "parts": parts,
            "files": _files(pk),
            "portal_order": order_of(pk),
            "can_open_portal_order": can_accession(reader),
            "may_open_portal_requisition": viewer,
            # Reveals are offered by the capability or by a use of emergency access in force.
            "viewer": grant is not None,
            # The reader's own use still open on this case, whatever now lets it read: its owner
            # can always end it (and is told when it gives nothing, or the capability decides).
            "emergency_use": emergency.use_in_force(reader, pk),
            "emergency_gives": emergency.use_of(grant) is not None,
            # The name is revealed by the patient's own reveal, decided for this case.
            "patient_name_url": reverse("patients:reveal", args=[facts.patient_pk, "name"])
            + f"?case={pk}",
            # Not on a cancelled case: a use gives nothing there (readable_cases leaves it out).
            "emergency_offer": not cancelled
            and grant is None
            and emergency.reading_is_eligible(reader, **reading),
            "can_withdraw": may_withdraw(reader),
            "can_accession": keeper,
            # A clinical case has no Grossing page, where a tissue case's labels are printed.
            "can_print_labels": facts.clinical_workflow and not closed_case and can_print(reader),
            "can_correct": keeper,
            "can_move": not closed_case
            and bool(roles["user_roles"].intersection(corrections.MOVE_ROLES)),
            "history": _history(pk, parts),
            "due": _due(facts, closed_case),
            **roles,
        }
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(request, "cases/case_detail.html", context)


def _due(facts, closed_case):
    """An open case's due date (cases.turnaround), or None: closed, or no active target."""
    if closed_case:
        return None
    from django.utils import timezone

    from .days import laboratory_date

    calendar = turnaround.load()
    return turnaround.due_of(
        calendar,
        laboratory_date(timezone.now()),
        facts.case_type_pk,
        facts.priority_pk,
        facts.received_at,
        facts.collected_on,
    )


@handles_patient_information
@require_http_methods(["GET", "POST"])
@login_required
def case_files(request, pk):
    require_accessioner(request.user)
    facts = get_object_or_404(case_references(request.user), pk=pk)
    if not readable_cases(request.user).filter(pk=pk).exists():
        raise Http404("This case was cancelled.")
    label = case_label(facts.number, facts.is_demonstration)
    record_url = reverse("cases:detail", kwargs={"pk": pk})
    form = FilesForm(request.POST or None, request.FILES or None)
    with one_reading():
        stage = with_status(Case.objects.filter(pk=pk)).values_list("status", flat=True).first()
    if is_closed(stage):
        # A closed case takes no file: the page says so and offers no form (cases.apps).
        if request.method == "POST":
            messages.error(
                request, f"{CLOSED_FILES.format(status=label_of(stage))} Nothing was saved."
            )
            return redirect(record_url)
        return render(
            request,
            "cases/case_files.html",
            {
                "page_title": f"Add files to {label}",
                "closed": CLOSED_FILES.format(status=label_of(stage)),
                "crumbs": [
                    ("Cases", reverse("cases:list")),
                    (label, record_url),
                    ("Add files", None),
                ],
                "cancel_url": record_url,
            },
        )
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
    use = emergency.use_of(grant)
    # The capability reveals on a cancelled case's page too (case_records); a use of emergency
    # access gives nothing on a cancelled case (readable_cases leaves it out).
    cases = readable_cases(reader) if use is not None else case_records(reader)
    if not cases.filter(pk=pk).exists():
        raise Http404("No such case.")
    return use


# The reveal's answer when the case has an age range but no clinical age (a date of birth after the
# collection day); an assistant's reveal answers the same (assistants.patient_lookups).
AGE_UNAVAILABLE = "Clinical age unavailable. Check the collection date and the patient record."


@handles_patient_information
@never_cache
@login_required
@require_POST
def collection_age(request, pk):
    """Reveal only the frozen clinical age on this case, with a read noted against its patient."""
    with transaction.atomic(), holding(request.user) as reader:
        use = _reveal_grant(request, reader, pk)
        cases = case_records(reader)  # a cancelled case's page keeps the capability's reveals
        if not reveal_confirmation.may_reveal(request):
            return reveal_confirmation_views.ask(request)
        row = get_object_or_404(
            cases.filter(age_range_upper_years__isnull=False).values(
                "patient_id", "number", "is_demonstration", "age_value", "age_unit", "age_estimated"
            ),
            pk=pk,
        )
        if row["age_value"] is None:
            answer = AGE_UNAVAILABLE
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
        parts = Part.objects.filter(case_id=case.pk, case__consultation__isnull=True)
        if not parts.filter(pk=part_pk).exists():
            raise Http404
        if not reveal_confirmation.may_reveal(request):
            return reveal_confirmation_views.ask(request)
        part = get_object_or_404(
            parts.select_related("case").only("container_label", "designator", "case__patient_id"),
            pk=part_pk,
        )
        access.note_read(
            request,
            AccessKind.REVEALED,
            target=part,
            emergency_use=use,
            patient_id=part.case.patient_id,
        )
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


# --- Correct, move or cancel a case (cases.corrections) -----------------------------------------
#
# Each page is drawn from one reading (core.concurrency.one_reading): the access decision and what
# it shows. A post is checked in a reading, then saved by the service, which checks everything
# again under its locks; a refusal draws the page again from a new reading, with what was typed
# and the revisions as they are now, so the person reviews and saves again.

CASE_READ = (
    "pk",
    "number",
    "is_demonstration",
    "client_id",
    "client__name",
    "site_id",
    "ordering_clinician_id",
    "submitter_reference",
    "priority_id",
    "collected_on",
    "collected_time",
    "received_at",
    "received_by_id",
    "received_via",
    "clinical_history",
    "clinical_diagnosis",
    "requisition_codes",
    "revision",
    "patient_id",
    # Named on a page drawn again after the case was moved (_patient_now), as the case's page names
    # it.
    "patient__number",
    "patient__is_demonstration",
)
PART_READ = (
    "pk",
    "designator",
    "site_text",
    "laterality",
    "procedure_id",
    "fixative_id",
    "containers",
    "pieces",
    "removed_at",
    "fixed_at",
    "revision",
    "case__number",
    "case__is_demonstration",
    "case__revision",
    "case__patient_id",
    "case__patient__number",
    "case__patient__is_demonstration",
)


def _keeper_case(request, pk):
    """In the page's reading: the reader, who must be a keeper, the case's columns (a cancelled
    case is not corrected: 404) and the menu's reading."""
    reader = reading_account(request)
    require_accessioner(reader)
    row = (
        Case.objects.filter(pk__in=readable_cases(reader).filter(pk=pk))
        .values(*CASE_READ, outside=Q(consultation__isnull=False))
        .first()
    )
    if row is None or (row["outside"] and not open_cases(reader).filter(pk=pk).exists()):
        raise Http404("No such case.")
    return reader, row, menu_reading(request, reader)


def _case_crumbs(pk, label, title):
    return [
        ("Cases", reverse("cases:list")),
        (label, reverse("cases:detail", args=[pk])),
        (title, None),
    ]


def _refused(form, refused, stale, changed_meanwhile):
    """Put the service's refusal on the form drawn again; when the page's claims are out of date
    and the service gave no reason (a form with field errors), say so."""
    if refused is not None:
        _errors(form, refused)
    elif stale:
        form.add_error(None, changed_meanwhile)


# What a correction page showed is the evidence it carries (corrections.issue, in its `shown`
# field): the service verifies it and compares it under its locks. On a refusal because the case
# changed meanwhile, the page is drawn again from a new reading with only the details the person
# changed from what they saw applied (the evidence's digests tell which).
SHOWN_SALT = corrections.EVIDENCE_SALT
SHOWN_MAX_AGE = corrections.EVIDENCE_MAX_AGE
CASE_FIELDS = (
    "site",
    "ordering_clinician",
    "submitter_reference",
    "priority",
    "collected_on",
    "collected_time",
    "received_at",
    "received_by",
    "received_via",
    "clinical_history",
    "clinical_diagnosis",
    "requisition_codes",
)
PART_FIELDS = (
    "site_text",
    "laterality",
    "procedure",
    "fixative",
    "containers",
    "pieces",
    "removed_at",
    "fixed_at",
)
# The same for a part of a clinical case.
SPECIMEN_FIELDS = ("specimen_type", "site_text", "containers")
SHOWN_HELPERS = ("received_shown", "removed_shown", "fixed_shown")
# The one claim a form still carries beside its evidence: the revision a kept draft was typed
# against (accounts.kept, the form's kept_revision), which may be older than the evidence's.
CLAIMS = ("expected_revision",)
_norm = corrections.shown_text
_label_digest = corrections.label_digest


def _shown_token(
    actor, form, case_id, *, initial=None, fields=(), label=None, choices=None, **claims
):
    """The evidence the page issues `actor` (corrections.issue): the record and the claims it was
    drawn with, the values of `fields` as `initial` draws them, and what the page shows of the
    records it refers to (`choices`: corrections.case_choices, part_choices, move_choices)."""
    values = {name: initial.get(name) for name in fields} if initial is not None else {}
    values.update(choices or {})
    return corrections.issue(
        actor=actor, form=form, case_id=case_id, values=values or None, label=label, **claims
    )


def _evidence(request, posted, form, pk, part_pk=None):
    """(the evidence `posted` carries, verified for this person, form and record, or None; whether
    it is still the page's own: a kept draft given back against an older revision posts that
    revision, and its changes are then listed for review, never applied)."""
    claim = corrections.read_evidence(
        posted.data.get("shown"), form=form, actor=request.user, case_id=pk, part_id=part_pk
    )
    if claim is None:
        return None, False
    revision = claim["part_revision"] if form == "part" else claim["revision"]
    return claim, posted.cleaned_data.get("expected_revision") == revision


def _patient_now(row, shown, key="patient"):
    """What a page drawn again after a refusal says of the patient the case belongs to now: (its
    number, marked when a demonstration patient, whether the case moved since the page was drawn),
    or None when it is still the patient the page showed. A page whose evidence cannot be trusted
    names it too: the person checks the patient before saving again."""
    if shown is not None and shown["patient"] == row[f"{key}_id"]:
        return None
    number = row[f"{key}__number"]
    if row[f"{key}__is_demonstration"]:
        number += " (demonstration)"
    return {"number": number, "moved": shown is not None}


def _as_data(form, name):
    """The text a form field is posted as, for the value an unbound form was drawn with."""
    bound = form[name]
    value = bound.value()
    if value is None or value == "":
        return ""
    if hasattr(bound.field, "queryset") or hasattr(bound.field, "choices"):
        return str(getattr(value, "pk", value))
    formatted = bound.field.widget.format_value(value)
    return "" if formatted is None else str(formatted)


def _display(form, name, text):
    """How the page shows a detail's posted text: a choice by its label, else the text."""
    field = form.fields[name]
    if hasattr(field, "choices"):
        for value, label in field.choices:
            if str(getattr(value, "value", value)) == text:
                return str(label)
    return text or "Not recorded"


def _relabelled(posted, shown, choices):
    """The choices that read differently now than when the posted page was drawn (renamed,
    retired, restored: corrections.RELABELLED), each with what it reads now, for the person to
    check (cases/_changed_meanwhile.html). `choices`: what the page drawn now shows of them."""
    if shown is None or not choices:
        return []
    listed, items = set(), []
    for key in sorted(choices, key=lambda key: not key.endswith("_row")):
        name, _, kind = key.rpartition("_")
        if name in listed or name not in posted.fields:
            continue
        if shown.get(key) == corrections.value_digest(key, choices[key]):
            continue
        listed.add(name)
        now = choices[key].partition("#")[2] if kind == "row" else "the choices offered changed"
        items.append({"label": posted.fields[name].label, "now": now or "Not recorded"})
    return items


def _changed_page(posted, current, fields, *, shown, label=None):
    """The data of a form drawn again after a refusal because the case or part changed since it
    was shown: the record as it is now (`current`, an unbound form drawn from a new reading, with
    its evidence and what it shows), with the details the person changed from what they saw
    (`shown`, the evidence the posted page carried, verified) applied to it. A detail somebody
    else changed too is shown as it is now and listed, with what was typed, for the person to
    decide (conflicts); a page whose evidence cannot be trusted (None) applies nothing and lists
    what was typed (unapplied). `label`: (the label as stored now, the label typed) for a holder's
    part form. Returns (data, conflicts, unapplied)."""
    data = posted.data.copy()
    conflicts, unapplied = [], []
    for name in fields:
        if name not in posted.fields or posted.fields[name].disabled:
            continue
        typed = posted.cleaned_data.get(name)
        now = current.initial.get(name)
        typed_text = posted.data.get(name, "")
        if shown is None:
            if _norm(typed) != _norm(now):
                shown_typed = _display(posted, name, typed_text)
                unapplied.append({"label": posted.fields[name].label, "typed": shown_typed})
            data[name] = _as_data(current, name)
            continue
        mine = corrections.value_digest(name, typed) != shown.get(name)
        theirs = corrections.value_digest(name, now) != shown.get(name)
        if mine and theirs and _norm(typed) != _norm(now):
            conflicts.append(
                {
                    "label": posted.fields[name].label,
                    "now": _display(current, name, _as_data(current, name)),
                    "typed": _display(posted, name, typed_text),
                }
            )
            data[name] = _as_data(current, name)
        elif not mine:
            data[name] = _as_data(current, name)
    if label is not None:
        stored, typed = label
        if shown is None and typed != stored:
            # Not applied, as every other detail of a page that cannot be trusted: listed for the
            # holder who typed it to enter again.
            unapplied.append({"label": "Container label", "typed": typed or "Not recorded"})
        if shown is None or _label_digest(typed) == shown.get("container_label"):
            data["container_label"] = stored
        elif _label_digest(stored) != shown.get("container_label") and typed != stored:
            conflicts.append({"label": "Container label", "now": stored, "typed": typed})
            data["container_label"] = stored
    for name in (*CLAIMS, *SHOWN_HELPERS, "shown"):
        if name in current.fields:
            data[name] = _as_data(current, name) if name != "shown" else current.initial["shown"]
    return data, conflicts, unapplied


def _correction_form(row, data=None, **kwargs):
    if row["outside"]:
        kwargs.setdefault("initial", initial_correction(row))
    return CaseCorrectionForm(
        data,
        client_id=row["client_id"],
        outside=row["outside"],
        current={
            "site_id": row["site_id"],
            "ordering_clinician_id": row["ordering_clinician_id"],
            "priority_id": row["priority_id"],
            "received_by_id": row["received_by_id"],
        },
        **kwargs,
    )


def _case_choices(row):
    return corrections.case_choices(
        site_id=row["site_id"],
        ordering_clinician_id=row["ordering_clinician_id"],
        priority_id=row["priority_id"],
        received_by_id=row["received_by_id"],
    )


def _drawn_correction(request, row, choices=None):
    """The correction form drawn from the case as read now, with the evidence of what it shows
    (`choices`: _case_choices of that reading, read here when not given)."""
    initial = initial_correction(row)
    initial["shown"] = _shown_token(
        request.user,
        "case",
        row["pk"],
        initial=initial,
        fields=CASE_FIELDS,
        choices=_case_choices(row) if choices is None else choices,
        revision=row["revision"],
        patient=row["patient_id"],
    )
    return _correction_form(row, initial=initial)


def _is_changed(refused):
    """Whether the service refused because what the page showed changed since."""
    if refused is None:
        return False
    groups = refused.error_dict.values() if hasattr(refused, "error_dict") else [refused.error_list]
    return any(error.code == corrections.CHANGED for errors in groups for error in errors)


@transaction.non_atomic_requests  # one_reading opens its own; the service its own
@require_http_methods(["GET", "POST"])
@login_required
def case_correct(request, pk):
    """Correct details: the case's accessioning details, with a reason. Keepers only. A save
    refused because the case changed since the page was drawn draws it again from a new reading,
    with only the details the person changed applied (_changed_page): a retry never puts back what
    somebody else saved meanwhile, and a case moved meanwhile is named by its new patient's
    number before anything typed is offered again."""
    refused = None
    posted = None
    shown = None
    if request.method == "POST":
        with one_reading():
            _reader, row, _roles = _keeper_case(request, pk)
            posted = _correction_form(row, request.POST)
            valid = posted.is_valid()
        if valid:
            claim, own = _evidence(request, posted, "case", pk)
            shown = claim if own else None
            try:
                if claim is not None and not own:
                    raise corrections.changed()
                corrections.correct_case(
                    actor=request.user,
                    case_id=pk,
                    shown=posted.cleaned_data["shown"],
                    reason=posted.cleaned_data["reason"],
                    **posted.details(),
                )
            except ValidationError as exc:
                refused = exc
            else:
                label = case_label(row["number"], row["is_demonstration"])
                messages.success(request, f"Case {label} corrected.")
                return redirect("cases:detail", pk=pk)
    conflicts, unapplied, relabelled, patient_now = [], [], [], None
    with one_reading():
        _reader, row, roles = _keeper_case(request, pk)
        if posted is not None and _is_changed(refused):
            choices = _case_choices(row)
            data, conflicts, unapplied = _changed_page(
                posted, _drawn_correction(request, row, choices), CASE_FIELDS, shown=shown
            )
            relabelled = _relabelled(posted, shown, choices)
            patient_now = _patient_now(row, shown)
            form = _correction_form(row, data)
            form.is_valid()
            _errors(form, refused)
        elif posted is not None:
            # Field errors, or another refusal: drawn as posted, with the evidence it was drawn
            # with, so a save is still checked against what the person saw.
            form = _correction_form(row, request.POST)
            form.is_valid()
            if refused is not None:
                _errors(form, refused)
        else:
            form = _drawn_correction(request, row)
        label = case_label(row["number"], row["is_demonstration"])
        title = "Correct details"
        response = render(
            request,
            "cases/case_correct.html",
            {
                "page_title": title,
                "case_label": label,
                "client_name": row["client__name"],
                "case_pk": pk,
                "outside": row["outside"],
                "keep_form": None if row["outside"] else "case-correct",
                "form": form,
                "conflicts": conflicts,
                "unapplied": unapplied,
                "relabelled": relabelled,
                "patient_now": patient_now,
                "crumbs": _case_crumbs(pk, label, title),
                "cancel_url": reverse("cases:detail", args=[pk]),
                **roles,
            },
        )
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=row["patient_id"])
    return response


@transaction.non_atomic_requests
@require_http_methods(["GET", "POST"])
@login_required
def case_cancel(request, pk):
    """Cancel case: with a reason; it keeps its number and records and leaves every list of
    work. Keepers only. What the page showed (its evidence: the case's revision and its patient)
    is compared when it is saved; a case changed since is drawn again for review, with the reason
    kept and, when it was moved, its new patient's number."""
    refused = None
    posted = None
    shown = None
    if request.method == "POST":
        with one_reading():
            _reader, row, _roles = _keeper_case(request, pk)
        posted = CancelForm(request.POST)
        if posted.is_valid():
            claim, own = _evidence(request, posted, "cancel", pk)
            shown = claim if own else None
            try:
                if claim is not None and not own:
                    raise corrections.changed()
                corrections.cancel_case(
                    actor=request.user,
                    case_id=pk,
                    shown=posted.cleaned_data["shown"],
                    reason=posted.cleaned_data["reason"],
                )
            except ValidationError as exc:
                refused = exc
            else:
                label = case_label(row["number"], row["is_demonstration"])
                messages.success(request, f"Case {label} cancelled.")
                return redirect("cases:detail", pk=pk)
    patient_now = None
    with one_reading():
        _reader, row, roles = _keeper_case(request, pk)
        claims = {
            "expected_revision": row["revision"],
            "shown": _shown_token(
                request.user,
                "cancel",
                pk,
                revision=row["revision"],
                patient=row["patient_id"],
            ),
        }
        if posted is not None and _is_changed(refused):
            # The case as it is now, for review: the evidence of this reading, the reason kept.
            data = posted.data.copy()
            data.update({name: str(value) for name, value in claims.items()})
            patient_now = _patient_now(row, shown)
            form = CancelForm(data)
            form.is_valid()
            _errors(form, refused)
        elif posted is not None:
            form = CancelForm(request.POST)
            form.is_valid()
            if refused is not None:
                _errors(form, refused)
        else:
            form = CancelForm(initial=claims)
        label = case_label(row["number"], row["is_demonstration"])
        title = "Cancel case"
        response = render(
            request,
            "cases/case_cancel.html",
            {
                "page_title": title,
                "case_label": label,
                "case_pk": pk,
                "form": form,
                "patient_now": patient_now,
                "crumbs": _case_crumbs(pk, label, title),
                "cancel_url": reverse("cases:detail", args=[pk]),
                **roles,
            },
        )
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=row["patient_id"])
    return response


def _part_row(reader, pk, part_pk, label=False):
    """The part's columns, of a case in work, and whether it has a container label; the label
    itself only with `label`, in the same statement, so a form shows one version of the part."""
    # Only local parts have editable labels. Decide which value can be returned in
    # the same query as the revision, even if another keeper saves a correction.
    extra = {}
    if label:
        extra["stored_label"] = models.Case(
            models.When(case__consultation__isnull=True, then="container_label")
        )
    row = (
        Part.objects.filter(pk=part_pk, case__in=readable_cases(reader).filter(pk=pk))
        .values(
            *PART_READ,
            has_label=~Q(container_label=""),
            specimen_type_id=F("clinical_specimen__specimen_type_id"),
            outside=Q(case__consultation__isnull=False),
            **extra,
        )
        .first()
    )
    if row is None or (row["outside"] and not open_cases(reader).filter(pk=pk).exists()):
        raise Http404("No such part in this case.")
    return row


def _part_form(row, holder, data=None, offered=None, **kwargs):
    """The part's correction form; `offered` (corrections.part_choices): the procedures and
    fixatives, or specimen types, read with the page's evidence, which the form draws instead of
    reading them again."""
    if row["specimen_type_id"] is not None:
        form = SpecimenCorrectionForm(data, holder=holder, current=row, **kwargs)
    else:
        form = PartCorrectionForm(
            data,
            holder=holder,
            outside=row["outside"],
            grouping=row["outside"] and row["containers"] is None,
            current={"procedure_id": row["procedure_id"], "fixative_id": row["fixative_id"]},
            **kwargs,
        )
    for name, records in (offered or {}).items():
        field = form.fields[name]
        empty = [("", field.empty_label)] if field.empty_label is not None else []
        field.choices = empty + [
            (field.prepare_value(record), field.label_from_instance(record)) for record in records
        ]
    return form


@handles_patient_information
@never_cache
@transaction.non_atomic_requests
@require_http_methods(["GET", "POST"])
@login_required
def part_correct(request, pk, part_pk):
    """Correct part: a part's details, with a reason. Keepers only; the container label only for
    a keeper who holds Can view patient information, for whom drawing the stored label is a
    reveal. What the page showed (its evidence: the part's revision and details, its case's
    revision and the patient the case named) is compared when it is saved: a form opened before
    the case moved saves nothing, and is drawn again from a new reading with only the person's own
    changes applied."""
    refused = None
    posted = None
    shown = None
    if request.method == "POST":
        with one_reading():
            reader = reading_account(request)
            require_accessioner(reader)
            row = _part_row(reader, pk, part_pk)
            posted = _part_form(row, may_view(reader), request.POST)
            valid = posted.is_valid()
        if valid:
            claim, own = _evidence(request, posted, "part", pk, part_pk)
            shown = claim if own else None
            try:
                if claim is not None and not own:
                    raise corrections.changed(corrections.PART_CHANGED_MEANWHILE)
                corrections.correct_part(
                    actor=request.user,
                    case_id=pk,
                    part_id=part_pk,
                    shown=posted.cleaned_data["shown"],
                    reason=posted.cleaned_data["reason"],
                    **posted.row(),
                )
            except ValidationError as exc:
                refused = exc
            else:
                label = case_label(
                    f"{row['case__number']}-{row['designator']}", row["case__is_demonstration"]
                )
                messages.success(request, f"Part {label} corrected.")
                return redirect("cases:detail", pk=pk)
    page = (pk, part_pk, posted, refused, shown)
    with one_reading():
        reader = reading_account(request)
        require_accessioner(reader)
        roles = menu_reading(request, reader)
        if not reading_may_see(roles["user_roles"], roles["user_capabilities"]):
            return _part_page(request, reader, roles, *page, holder=False)
    # The form may show the stored container label: drawing it is a reveal, decided in its own
    # transaction with the account held (core.reveal_confirmation).
    with transaction.atomic(), holding(request.user) as held:
        if held is None:
            raise PermissionDenied
        require_accessioner(held)
        roles = menu_reading(request, held)
        return _part_page(request, held, roles, *page, holder=may_view(held))


def _part_page(request, reader, roles, pk, part_pk, posted, refused, shown, *, holder):
    changed = posted is not None and _is_changed(refused)
    conflicts, unapplied, relabelled, patient_now = [], [], [], None
    # The stored label is read, and its reveal recorded, only when the page serves it: drawn for
    # the first time, or drawn again from a new reading. A form drawn again as posted shows what
    # was typed, not the stored label (no read). Every branch reads the part once, the label (when
    # served) in the same statement, so the label and the revision the form claims are of one
    # version of the part: a person who must confirm first is asked when that reading has a label,
    # and is otherwise drawn the part as that reading has it, with none.
    wants_label = holder and (posted is None or changed)
    read_label, recent = reveal_confirmation.check(request) if wants_label else (False, False)
    row = _part_row(reader, pk, part_pk, read_label)
    holder = holder and not row["outside"]
    serves_label = holder and wants_label and row["has_label"]
    if serves_label and not read_label:
        return reveal_confirmation_views.ask(request)
    stored_label = row["stored_label"] if serves_label else ""
    if row["specimen_type_id"] is not None:
        choices, offered = corrections.specimen_choices(specimen_type_id=row["specimen_type_id"])
        initial, fields = initial_specimen(row, stored_label if holder else None), SPECIMEN_FIELDS
    else:
        choices, offered = corrections.part_choices(
            procedure_id=row["procedure_id"], fixative_id=row["fixative_id"]
        )
        initial, fields = initial_part(row, stored_label if holder else None), PART_FIELDS
    initial["shown"] = _shown_token(
        request.user,
        "part",
        pk,
        initial=initial,
        fields=fields,
        label=stored_label if holder else None,
        choices=choices,
        revision=row["case__revision"],
        patient=row["case__patient_id"],
        part_id=part_pk,
        part_revision=row["revision"],
    )
    if changed:
        typed_label = posted.cleaned_data.get("container_label", "") if holder else None
        data, conflicts, unapplied = _changed_page(
            posted,
            _part_form(row, holder, initial=initial, offered=offered),
            fields,
            shown=shown,
            label=(stored_label, typed_label) if holder else None,
        )
        relabelled = _relabelled(posted, shown, choices)
        patient_now = _patient_now(row, shown, key="case__patient")
        form = _part_form(row, holder, data, offered=offered)
        form.is_valid()
        _errors(form, refused)
        # Served only where the page shows the stored label (not the label the person typed).
        serves_label = serves_label and data.get("container_label") == stored_label
    elif posted is not None:
        form = _part_form(row, holder, request.POST, offered=offered)
        form.is_valid()
        if refused is not None:
            _errors(form, refused)
    else:
        form = _part_form(row, holder, initial=initial, offered=offered)
    if serves_label:
        if recent:
            reveal_confirmation.remember(request)
        access.note(
            request,
            AccessKind.REVEALED,
            target=Part(pk=part_pk),
            patient_id=row["case__patient_id"],
        )
    case = case_label(row["case__number"], row["case__is_demonstration"])
    part = f"{row['case__number']}-{row['designator']}"
    title = f"Correct part {row['designator']}"
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=row["case__patient_id"])
    return render(
        request,
        "cases/part_correct.html",
        {
            "page_title": title,
            "case_label": case,
            "part_label": part,
            "holder": holder,
            "outside": row["outside"],
            "grouping": row["outside"] and row["containers"] is None,
            "form": form,
            "conflicts": conflicts,
            "unapplied": unapplied,
            "relabelled": relabelled,
            "patient_now": patient_now,
            "crumbs": _case_crumbs(pk, case, title),
            "cancel_url": reverse("cases:detail", args=[pk]),
            **roles,
        },
    )


# --- Move to another patient --------------------------------------------------------------------

# The move's comparison is its evidence (corrections.issue, form "move": the case's revision, the
# patient it names and the patient chosen, each at its revision): in the form, and in the page's
# address (?shown=, put there by the page's script, data-vr-address), never in the session. Each
# tab keeps its own comparison: opened again from its address (after Confirm it is you, say), the
# page draws that comparison from a new reading.
MOVE_ADDRESS = "shown"
COMPARISON_GONE = (
    "This comparison was opened too long ago, or for another person, so it is not shown. Find the "
    "patient again."
)


def _mover_case(request, pk):
    """In the page's reading: the reader, who must be a supervisor (corrections.may_move), the
    case's facts (a case in work) and the menu's reading."""
    reader = reading_account(request)
    if not corrections.may_move(reader):
        raise PermissionDenied("Your role does not permit this action.")
    facts = case_facts(reader, pk, clinical=True)
    if facts is None:
        raise Http404("No such case.")
    return reader, facts, menu_reading(request, reader)


def _current_patient(reader, facts):
    """The facts of the patient the case names (number, sex, age range, demonstration mark,
    revision), whatever its status, read by its number (patients.selectors)."""
    return patient_by_number(reader, facts.patient_number, day=facts.collected_on)


def _chosen_patient(reader, pk, facts):
    """The facts of the active patient chosen to move the case to, or None (also when the case
    names that patient now)."""
    if pk is None or pk == facts.patient_pk:
        return None
    return offered_patient(reader, pk, day=facts.collected_on)


def _move_found(request, reader, facts, text):
    """The active patients `text` finds, other than the case's own, as (pk.revision, label)
    choices, each found by an identifier noted; and the finder's answer."""
    found = find_patients(reader, text)
    active = [row for row in found.patients if row.is_active and row.pk != facts.patient_pk]
    for row in found.by_identifier:
        if row.is_active and row.pk != facts.patient_pk:
            access.note(request, AccessKind.FOUND, target=Patient(pk=row.pk))
    return [(f"{row.pk}.{row.revision}", _label(row)) for row in active], found


@handles_patient_information
@never_cache
@transaction.non_atomic_requests
@require_http_methods(["GET", "POST"])
@login_required
def case_move(request, pk):
    """Move to another patient: find the patient (posted, by number or an identifier's exact
    value), compare both by number, sex and age range, then move with a reason and a check.
    Supervisors only. Never reads a patient's name: a holder reveals it through the patients
    app's own reveal. The comparison is its evidence, in the form and in the page's address
    (MOVE_ADDRESS), so the page opened again from that address (after Confirm it is you, say)
    draws the same comparison from a new reading; a chosen patient no longer offered is said so,
    with the reason kept for the next choice."""
    posted = request.POST if request.method == "POST" else {}
    step = "find" if "find" in posted else posted.get("step", "")
    refused = None
    if step == "move":
        with one_reading():
            _reader, facts, _roles = _mover_case(request, pk)
        form = MoveForm(request.POST)
        if form.is_valid():
            try:
                correction = corrections.move_case(
                    actor=request.user,
                    case_id=pk,
                    shown=form.cleaned_data["shown"],
                    reason=form.cleaned_data["reason"],
                )
            except ValidationError as exc:
                refused = exc
            else:
                label = case_label(facts.number, facts.is_demonstration)
                moved_to = correction.after.get("patient", "")
                messages.success(request, f"Case {label} moved to {moved_to}.")
                return redirect("cases:detail", pk=pk)
    with one_reading():
        reader, facts, roles = _mover_case(request, pk)
        current = _current_patient(reader, facts)
        context = {
            "page_title": "Move to another patient",
            "case": facts,
            "case_label": case_label(facts.number, facts.is_demonstration),
            "current": current,
            "viewer": reading_may_see(roles["user_roles"], roles["user_capabilities"]),
            "cancel_url": reverse("cases:detail", args=[pk]),
            "restart_url": reverse("cases:move", args=[pk]),
            **roles,
        }
        context["crumbs"] = _case_crumbs(pk, context["case_label"], context["page_title"])
        kept_reason = str(posted.get("reason", "")).strip()[: corrections.REASON_LIMIT]
        # The comparison asked for: the one the form posted, or the one in the page's address.
        compared = None
        if step == "move":
            compared = posted.get("shown")
        elif request.method == "GET":
            compared = request.GET.get(MOVE_ADDRESS)
        chosen, stale = None, False
        if compared:
            claim = corrections.read_evidence(compared, form="move", actor=request.user, case_id=pk)
            chosen = _chosen_patient(reader, claim["to"], facts) if claim is not None else None
            if chosen is not None:
                now = (facts.revision, current.pk, current.revision, chosen.revision)
                stale = now != (
                    claim["revision"],
                    claim["patient"],
                    claim["patient_revision"],
                    claim["to_revision"],
                ) or not corrections.shows(
                    claim, corrections.move_choices(patient_sex=current.sex, to_sex=chosen.sex)
                )
            else:
                # The patient chosen is no longer offered, or the comparison cannot be read: said
                # so, the reason kept for the next choice.
                gone = corrections.TARGET_GONE if claim is not None else COMPARISON_GONE
                context.update(refusal=gone, kept_reason=kept_reason)
        find_form = None
        if chosen is None:
            text = str(posted.get("patient_lookup", "")).strip()
            choices, found = [], None
            if step in ("find", "choose") and text:
                if len(text) <= MoveFindForm.base_fields["patient_lookup"].max_length:
                    choices, found = _move_found(request, reader, facts, text)
            if step == "choose":
                find_form = MoveFindForm(posted, found=choices)
                if find_form.is_valid():
                    to_pk, _revision = find_form.chosen()
                    chosen = _chosen_patient(reader, to_pk, facts)
                if chosen is None:
                    context["kept_reason"] = kept_reason
            elif step == "find":
                context["kept_reason"] = kept_reason
                data = posted.copy()
                data.pop("patient", None)
                if len(choices) == 1 and not found.more:
                    data["patient"] = choices[0][0]
                find_form = quiet(MoveFindForm(data, found=choices))
                context["found_none"] = bool(text) and not choices
                context["more_patients"] = found.more if found else False
            elif step != "move":
                find_form = MoveFindForm()
        if chosen is not None:
            token = corrections.issue(
                actor=request.user,
                form="move",
                case_id=pk,
                revision=facts.revision,
                patient=current.pk,
                patient_revision=current.revision,
                to=chosen.pk,
                to_revision=chosen.revision,
                values=corrections.move_choices(patient_sex=current.sex, to_sex=chosen.sex),
            )
            if step == "move":
                data = request.POST.copy()
                data["shown"] = token
                if stale:
                    data.pop("confirm", None)  # confirmed against what the page shows now
                form = MoveForm(data)
                form.is_valid()
                _refused(form, refused, stale, corrections.PATIENT_MOVED_MEANWHILE)
            else:
                form = MoveForm(initial={"shown": token, "reason": kept_reason})
            context.update(
                chosen=chosen,
                form=form,
                address=reverse("cases:move", args=[pk], query={MOVE_ADDRESS: token}),
            )
        else:
            context.update(find_form=find_form or MoveFindForm())
        response = render(request, "cases/case_move.html", context)
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return response
