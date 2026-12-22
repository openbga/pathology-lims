"""The charge pages: Charge rules (Setup), a case's Charge lines, the Charge lines list and Charge
exports (docs/roadmap.md, "Charge lines and their export").

Billing staff and the rules' keepers read the rules and the lines (billing.permissions); keepers
change the rules, billing staff make, add, review and void lines, and billing staff with Can view
patient information export them and download the files. Every change goes to billing.rules or
billing.charges, which check everything again under their locks. A case's page is noted as a read
of the case; an export file is a reveal of the patient of every case in it (core.access), decided
after Confirm it is you where the laboratory asks for it (core.reveal_confirmation).
"""

import csv

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.acting import hold_actor
from cases.models import Case
from cases.selectors import case_records
from catalog.views import _contention, _errors
from core import access, reveal_confirmation, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind, AuditEvent
from core.patient_information import handles_patient_information

from . import charges, rules
from .forms import (
    ChargeLineFilter,
    ExportFilter,
    ExportForm,
    LineForm,
    ReviewLinesForm,
    RuleEditForm,
    RuleForm,
    VoidForm,
)
from .models import STATE_CONDITIONS, ChargeExport, ChargeLine, ChargeRule, LineState
from .permissions import (
    can_bill,
    can_export,
    can_keep_rules,
    require_biller,
    require_charge_reader,
    require_exporter,
    require_rule_keeper,
)
from .selectors import charge_lines, export_rows

RULES_TITLE = "Charge rules"
LINES_TITLE = "Charge lines"
EXPORTS_TITLE = "Charge exports"
SECTION = "Setup"
RULE_TYPE = ChargeRule._meta.label_lower
STATE_TONES = {
    LineState.TO_REVIEW: "info",
    LineState.READY: "success",
    LineState.EXPORTED: "neutral",
    LineState.VOIDED: "neutral",
}
CANCELLED = (
    "This case is cancelled: it takes no new charge lines. Its lines can still be reviewed or "
    "voided."
)


def _demonstration():
    return charges.sealed_demonstration()


# --- Charge rules -------------------------------------------------------------------------------


def _rule_changes(before, after):
    rows = (
        ("Code", "code"),
        ("Description", "description"),
        ("Units", "units"),
        ("Component", "component"),
        ("Active", "is_active"),
    )

    def shown(value):
        if isinstance(value, bool):
            return "Yes" if value else "No"
        return "" if value is None else str(value)

    return [
        (label, shown(before.get(name)), shown(after.get(name)))
        for label, name in rows
        if name in after and before.get(name) != after.get(name)
    ]


def _rule_history(found):
    names = {rule.pk: rule.code for rule in found}
    entries = []
    events = (
        AuditEvent.objects.filter(object_type=RULE_TYPE)
        .select_related("actor")
        .order_by("occurred_at", "id")
    )
    for event in events:
        before, after = event.before or {}, event.after or {}
        created = event.action.endswith(".created")
        code = names.get(int(event.object_id), "a rule")
        entries.append(
            {
                "title": f"Rule {'added' if created else 'changed'}: {code}",
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "changes": [] if created else _rule_changes(before, after),
                "detail": after.get("description") if created else None,
            }
        )
    return entries


@transaction.non_atomic_requests
@login_required
@require_GET
def rule_list(request):
    with one_reading():
        reader = reading_account(request)
        require_charge_reader(reader)
        roles = menu_reading(request, reader)
        found = list(
            ChargeRule.objects.select_related("stain", "procedure").order_by(
                "-is_active", "event", "code", "pk"
            )
        )
        context = {
            "page_title": RULES_TITLE,
            "section": SECTION,
            "rules": found,
            "active_rules": sum(1 for rule in found if rule.is_active),
            "can_keep": can_keep_rules(reader),
            "history": _rule_history(found),
            "demonstration": _demonstration(),
            **roles,
        }
    return render(request, "billing/rules.html", context)


def _rule_crumbs(title):
    return [(SECTION, None), (RULES_TITLE, reverse("billing:rules")), (title, None)]


@login_required
@require_http_methods(["GET", "POST"])
def rule_create(request):
    require_rule_keeper(request.user)
    form = RuleForm(request.POST if request.method == "POST" else None)
    back = reverse("billing:rules")
    if request.method == "POST" and form.is_valid():
        try:
            rule = rules.create_rule(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, f"Rule {rule.code} added.")
            return redirect(back)
    title = "New charge rule"
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": title,
            "submit_label": "Create rule",
            "form": form,
            "keep": "charge-rule-new",
            "crumbs": _rule_crumbs(title),
            "cancel_url": back,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def rule_edit(request, pk):
    require_rule_keeper(request.user)
    rule = get_object_or_404(ChargeRule.objects.select_related("stain", "procedure"), pk=pk)
    form = RuleEditForm(
        request.POST if request.method == "POST" else None,
        initial={
            "expected_revision": rule.revision,
            "code": rule.code,
            "description": rule.description,
            "units": rule.units,
            "component": rule.component,
            "is_active": rule.is_active,
        },
    )
    back = reverse("billing:rules")
    if request.method == "POST" and form.is_valid():
        try:
            rules.update_rule(actor=request.user, rule_id=rule.pk, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, "Changes recorded with their reason.")
            return redirect(back)
    elif form.is_bound:
        posted = form.data.get("expected_revision")
        if posted not in (None, "", str(rule.revision)):
            form.add_error(None, rules.RULE_CHANGED)
    title = f"Edit the rule {rule.code}"
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": title,
            "submit_label": "Save changes",
            "form": form,
            "object": rule,
            "inactive_notice": "This rule is retired and makes no new lines.",
            "crumbs": _rule_crumbs(f"Rule {rule.code} · {rule.charged_for}"),
            "cancel_url": back,
        },
    )


# --- A case's charge lines ----------------------------------------------------------------------


def _case(reader, case_id):
    found = (
        case_records(reader)
        .filter(pk=case_id)
        .values_list("pk", "number", "is_demonstration", "patient_id", "cancelled_at", named=True)
        .first()
    )
    if found is None:
        raise Http404("No such case.")
    return found


def _closed_to_lines(case):
    """Why the case takes no new line, or "": cancelled, or a demonstration case outside the
    sealed demonstration (billing.charges._locked_case refuses both)."""
    if case.cancelled_at is not None:
        return CANCELLED
    if case.is_demonstration and not charges.sealed_demonstration():
        return charges.DEMONSTRATION
    return ""


def _case_crumbs(case, *tail):
    back = reverse("cases:detail", args=[case.pk])
    if not tail:
        return [("Cases", reverse("cases:list")), (case.number, back), (LINES_TITLE, None)]
    lines_url = reverse("billing:case-lines", args=[case.pk])
    return [
        ("Cases", reverse("cases:list")),
        (case.number, back),
        (LINES_TITLE, lines_url),
        *tail,
    ]


def _rows(lines):
    return [{"line": line, "state": line.state, "tone": STATE_TONES[line.state]} for line in lines]


@transaction.non_atomic_requests
@login_required
@require_GET
def case_lines(request, case_id):
    with one_reading():
        reader = reading_account(request)
        require_charge_reader(reader)
        case = _case(reader, case_id)
        roles = menu_reading(request, reader)
        lines = list(
            ChargeLine.objects.filter(case_id=case.pk)
            .select_related("rule", "created_by", "reviewed_by", "voided_by")
            .order_by("service_date", "pk")
        )
        biller = can_bill(reader)
        active_rules = ChargeRule.objects.filter(is_active=True).exists()
    rows = _rows(lines)
    to_review = [row["line"].pk for row in rows if row["state"] == LineState.TO_REVIEW]
    count = len(to_review)
    access.note(request, AccessKind.RECORD, target=Case(pk=case.pk), patient_id=case.patient_id)
    blocked = _closed_to_lines(case)
    return render(
        request,
        "billing/case_lines.html",
        {
            **roles,
            "page_title": f"{LINES_TITLE} · {case.number}",
            "case": case,
            "rows": rows,
            "to_review": to_review,
            "review_form": ReviewLinesForm(initial={"lines": to_review}),
            "review_label": f"Mark {count} line{'s' if count != 1 else ''} reviewed",
            "can_bill": biller,
            "can_make": biller and not blocked,
            "active_rules": active_rules,
            "blocked": blocked,
            "crumbs": _case_crumbs(case),
        },
    )


@require_POST
@login_required
def make_lines(request, case_id):
    require_biller(request.user)
    back = reverse("billing:case-lines", args=[case_id])
    try:
        made = charges.make_lines(actor=request.user, case_id=case_id)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    except DatabaseError:
        messages.error(request, "The case changed while the lines were made. Try again.")
    else:
        if made:
            messages.success(
                request,
                f"{len(made)} charge line{'s' if len(made) != 1 else ''} made from the rules.",
            )
        else:
            messages.info(request, "No new charge lines: every line the active rules give exists.")
    return redirect(back)


@require_POST
@login_required
def review_lines(request, case_id):
    require_biller(request.user)
    back = reverse("billing:case-lines", args=[case_id])
    try:
        ids = [int(value) for value in request.POST.getlist("lines")]
    except ValueError:
        ids = None
    try:
        if ids is None:
            raise ValidationError(charges.LINES_CHANGED)
        reviewed = charges.review_lines(actor=request.user, case_id=case_id, line_ids=ids)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    except DatabaseError:
        messages.error(request, charges.LINES_CHANGED)
    else:
        count = len(reviewed)
        messages.success(request, f"{count} line{'s' if count != 1 else ''} marked reviewed.")
    return redirect(back)


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def line_add(request, case_id):
    require_biller(request.user)
    form = LineForm(request.POST if request.method == "POST" else None)
    back = reverse("billing:case-lines", args=[case_id])
    if request.method == "POST" and form.is_valid():
        try:
            charges.add_line(actor=request.user, case_id=case_id, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, "Charge line added.")
            return redirect(back)
    with one_reading():
        reader = reading_account(request)
        require_biller(reader)
        case = _case(reader, case_id)
        roles = menu_reading(request, reader)
    access.note(request, AccessKind.RECORD, target=Case(pk=case.pk), patient_id=case.patient_id)
    blocked = _closed_to_lines(case)
    title = "Add a charge line"
    return render(
        request,
        "billing/line_form.html",
        {
            **roles,
            "page_title": title,
            "submit_label": "Add line",
            "case": case,
            "form": form if not blocked or form.is_bound else None,
            "blocked": blocked,
            "line": None,
            "cancel_url": back,
            "crumbs": _case_crumbs(case, (title, None)),
        },
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def line_void(request, case_id, pk):
    require_biller(request.user)
    form = VoidForm(request.POST if request.method == "POST" else None)
    back = reverse("billing:case-lines", args=[case_id])
    if request.method == "POST" and form.is_valid():
        try:
            charges.void_line(
                actor=request.user, case_id=case_id, line_id=pk, reason=form.cleaned_data["reason"]
            )
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, "Charge line voided.")
            return redirect(back)
    with one_reading():
        reader = reading_account(request)
        require_biller(reader)
        case = _case(reader, case_id)
        roles = menu_reading(request, reader)
        line = ChargeLine.objects.filter(case_id=case.pk, pk=pk).first()
    if line is None:
        raise Http404("No such charge line.")
    blocked = ""
    if line.voided_at is not None:
        blocked = charges.VOIDED
    elif line.export_id is not None:
        blocked = charges.EXPORTED
    access.note(request, AccessKind.RECORD, target=Case(pk=case.pk), patient_id=case.patient_id)
    title = "Void a charge line"
    return render(
        request,
        "billing/line_form.html",
        {
            **roles,
            "page_title": title,
            "submit_label": "Void line",
            "case": case,
            "line": line,
            "form": form if form.is_bound or not blocked else None,
            "blocked": blocked,
            "cancel_url": back,
            "crumbs": _case_crumbs(case, (title, None)),
        },
    )


# --- The Charge lines list ----------------------------------------------------------------------

LINE_COLUMNS = {
    "case": ("case__case_type__prefix", "case__year", "case__sequence"),
    "service": "service_date",
    "code": "code",
    "units": "units",
    "created": "created_at",
}


def _refine_lines(rows, cleaned):
    if state := cleaned.get("state"):
        rows = rows.filter(STATE_CONDITIONS[state])
    if start := cleaned.get("service_from"):
        rows = rows.filter(service_date__gte=start)
    if end := cleaned.get("service_to"):
        rows = rows.filter(service_date__lte=end)
    return rows


LINE_FILTERS = {
    "form_class": ChargeLineFilter,
    "search_fields": ("case__number", "code"),
    "refine": _refine_lines,
}


@transaction.non_atomic_requests
@login_required
@require_GET
def line_list(request):
    with one_reading():
        reader = reading_account(request)
        require_charge_reader(reader)
        return list_response(
            request,
            queryset=charge_lines(reader).select_related("case"),
            columns=LINE_COLUMNS,
            default_sort="service",
            template="billing/lines.html",
            title=LINES_TITLE,
            placeholder="Case number or code",
            inline=("state",),
            more=("service_from", "service_to"),
            present=_rows,
            extra=menu_reading(request, reader),
            **LINE_FILTERS,
        )


# --- Charge exports -----------------------------------------------------------------------------

EXPORT_COLUMNS = {"exported": "exported_at", "lines": "line_count", "period": "period_from"}


@transaction.non_atomic_requests
@login_required
@require_GET
def export_list(request):
    with one_reading():
        reader = reading_account(request)
        require_charge_reader(reader)
        return list_response(
            request,
            queryset=ChargeExport.objects.select_related("exported_by"),
            columns=EXPORT_COLUMNS,
            default_sort="-exported",
            template="billing/exports.html",
            title=EXPORTS_TITLE,
            form_class=ExportFilter,
            refine=lambda rows, cleaned: rows,
            extra={
                "can_export": can_export(reader),
                "ready": charge_lines(reader).filter(STATE_CONDITIONS[LineState.READY]).count(),
                **menu_reading(request, reader),
            },
        )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def export_create(request):
    require_exporter(request.user)
    form = ExportForm(request.POST if request.method == "POST" else None)
    back = reverse("billing:exports")
    if request.method == "POST" and form.is_valid():
        try:
            export = charges.export_lines(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(
                request,
                f"Export {export.pk} recorded with {export.line_count} "
                f"line{'s' if export.line_count != 1 else ''}. Download its file below.",
            )
            return redirect(back)
    with one_reading():
        reader = reading_account(request)
        require_exporter(reader)
        roles = menu_reading(request, reader)
    title = "New charge export"
    return render(
        request,
        "billing/export_form.html",
        {
            **roles,
            "page_title": title,
            "submit_label": "Export lines",
            "form": form,
            "cancel_url": back,
            "crumbs": [(EXPORTS_TITLE, back), (title, None)],
        },
    )


@handles_patient_information
@login_required
@require_GET
def export_file(request, pk):
    """The export's file: every line with its patient's details and coverage, as text/csv. A
    reveal of each case's patient, noted with the answer."""
    with transaction.atomic():
        reader = hold_actor(request.user)
        if reader is None:
            raise PermissionDenied("Your role does not permit this action.")
        require_exporter(reader)
        export = get_object_or_404(ChargeExport, pk=pk)
        if not reveal_confirmation.may_reveal(request):
            return reveal_confirmation_views.ask(request)
        rows, cases = export_rows(export)
    response = HttpResponse(
        content_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{export.filename}"'},
    )
    writer = csv.writer(response, quoting=csv.QUOTE_ALL)
    for row in rows:
        writer.writerow([spreadsheet_text(value) for value in row])
    access.note(request, AccessKind.FILE, target=export)
    for case_id, patient_id in cases.items():
        access.note(request, AccessKind.REVEALED, target=Case(pk=case_id), patient_id=patient_id)
    return response


def spreadsheet_text(value):
    """A cell a spreadsheet will not read as a formula (cytology.statistics_views)."""
    from cytology.statistics_views import _spreadsheet_text

    return _spreadsheet_text(value)
