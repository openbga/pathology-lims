"""Staff requisition follow-up from a case, with the evidence each action was shown."""

from dataclasses import dataclass

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from attachments.models import Attachment
from attachments.services import may_withdraw, withdraw_attachment
from cases.models import Case
from cases.permissions import can_accession, require_accessioner
from cases.selectors import case_facts
from cases.status import CANCELLED, is_closed
from core import access
from core.concurrency import one_reading, reading_account
from core.models import AccessKind
from core.patient_information import handles_patient_information, may_view

from . import forms, selectors, services
from .models import Outcome, Result

DEFICIENCIES = "requisition-deficiencies"
ORAL_REQUEST = "oral-request"


@dataclass(frozen=True)
class Action:
    title: str
    result: str
    section: str


ACTIONS = {
    "raise": Action("Record deficiency", "Deficiency recorded.", DEFICIENCIES),
    "contact": Action("Record client contact", "Client contact recorded.", DEFICIENCIES),
    "decide": Action("Record decision", "Decision recorded.", DEFICIENCIES),
    "oral": Action("Record oral request", "Oral request recorded.", ORAL_REQUEST),
    "solicit": Action("Record solicitation", "Solicitation recorded.", ORAL_REQUEST),
    "authorize": Action(
        "Attach written authorization", "Written authorization attached.", ORAL_REQUEST
    ),
}


def _case_url(pk, section):
    return reverse("cases:detail", args=[pk], fragment=section)


def _issue_can_change(facts, issue):
    return (
        facts.status != CANCELLED
        and not issue["decision"]
        and (not is_closed(facts.status) or not issue["holding"])
    )


def case_follow_up(reader, facts, *, patient_viewer):
    """Private intake history on a case page. Emergency access does not give authorization files."""
    if not can_accession(reader):
        return {}
    issues = selectors.case_deficiencies(reader, facts.pk)
    for issue in issues:
        issue["can_follow_up"] = _issue_can_change(facts, issue)
    oral = selectors.case_oral_request(reader, facts.pk)
    if oral:
        for number, row in enumerate(oral["files"], 1):
            row["label"] = f"Authorization {number}"
            row["download"] = patient_viewer and (not row["withdrawn_at"] or may_withdraw(reader))
            row["withdraw"] = (
                patient_viewer
                and may_withdraw(reader)
                and not row["withdrawn_at"]
                and facts.status != CANCELLED
            )
    return {
        "intake_history": True,
        "deficiencies": issues,
        "oral_request": oral,
        "can_raise_deficiency": not is_closed(facts.status),
        "can_record_oral": not is_closed(facts.status) and oral is None,
        "can_follow_oral": facts.status != CANCELLED,
    }


def _case(reader, pk):
    require_accessioner(reader)
    facts = case_facts(reader, pk, records=True, clinical=True)
    if facts is None:
        raise Http404("No such case.")
    return facts


def _record_in(records, target_id):
    row = next((row for row in records if row["pk"] == target_id), None)
    if row is None:
        raise Http404("No such record on this case.")
    return row


def _action_context(reader, facts, action, target_id):
    context = {"case": facts}
    options = {}
    if action in ("raise", "oral"):
        if is_closed(facts.status):
            context["blocked"] = "This case is closed."
        if action == "oral":
            if selectors.case_oral_request(reader, facts.pk):
                context["blocked"] = "This case already has an oral request."
            form_class = forms.OralForm
        else:
            form_class = forms.RaiseForm
            parts = selectors.part_statuses(reader, facts.pk)
            reasons = list(selectors.offered_reasons(reader))
            context["has_deficiency_reasons"] = bool(reasons)
            options.update(
                reasons=reasons,
                part_choices=[
                    (pk, f"Part {row.designator}") for pk, row in parts.items() if not row.rejected
                ],
            )
    elif action in ("contact", "decide"):
        issues = selectors.case_deficiencies(reader, facts.pk)
        issue = _record_in(issues, target_id)
        context["issue"] = issue
        if not _issue_can_change(facts, issue):
            context["blocked"] = (
                "This deficiency already has a decision."
                if issue["decision"]
                else "This case is closed for this action."
            )
        if action == "contact":
            context["recording_contact"] = True
            form_class = forms.ContactForm
            options.update(actor=reader, case_id=facts.pk, confirm_relabel=issue["holding"])
        else:
            form_class = forms.DecisionForm
            parts = selectors.part_statuses(reader, facts.pk)
            remaining = {pk: row for pk, row in parts.items() if not row.rejected}
            affected = {pk: row for pk, row in remaining.items() if issue["part_id"] in (None, pk)}
            affected = selectors.with_results(facts.pk, affected)
            terminal = issue["holding"] and bool(affected) and affected.keys() == remaining.keys()
            material = issue["holding"] and any(row.has_material for row in affected.values())
            context.update(
                affected=list(affected.values()),
                material=material,
                terminal=terminal,
                diagnosed=issue["holding"] and any(row.diagnosed for row in affected.values()),
                other_open=[
                    row
                    for row in issues
                    if row["pk"] != issue["pk"]
                    and not row["decision"]
                    and (terminal or row["part_id"] in affected)
                ]
                if issue["holding"]
                else [],
            )
            options.update(
                issue=issue,
                material=material,
                results=any(row.results for row in affected.values()),
                terminal=terminal,
                receipt_corrections=selectors.receipt_history(reader, facts.pk)["corrections"]
                if facts.consultation_workflow and issue["holding"]
                else 0,
            )
    else:
        oral = selectors.case_oral_request(reader, facts.pk)
        context["oral"] = _record_in([oral] if oral else [], target_id)
        if facts.status == CANCELLED:
            context["blocked"] = "This case was cancelled. The oral request stays in its history."
        if action == "solicit":
            form_class = forms.ContactForm
            options.update(actor=reader, case_id=facts.pk, confirm_relabel=False)
        else:
            form_class = forms.AuthorizationForm
    return context, form_class, options


def _save(action, actor, case_id, target_id, form):
    base = {"actor": actor, "case_id": case_id, "shown": form.cleaned_data["shown"]}
    if action == "raise":
        services.raise_deficiency(**base, **form.deficiency_values("part_id"))
    elif action in ("contact", "solicit"):
        target = {"deficiency_id" if action == "contact" else "oral_request_id": target_id}
        services.record_contact(**base, **target, **form.service_values())
    else:
        data = {name: value for name, value in form.cleaned_data.items() if name != "shown"}
        if action == "decide":
            services.decide(**base, deficiency_id=target_id, **data)
        elif action == "oral":
            services.record_oral_request(**base, **data)
        else:
            services.attach_authorization(**base, oral_request_id=target_id, **data)


def _errors(form, error):
    if not hasattr(error, "error_dict"):
        form.add_error(None, error)
        return
    names = {
        "reason_id": "deficiency_reason",
        "part_id": "deficiency_part",
        "holding": "deficiency_kind",
        "note": "deficiency_note",
    }
    for name, errors in error.error_dict.items():
        field = name if name in form.fields else names.get(name)
        form.add_error(field if field in form.fields else None, errors)


def _posted_form(
    request, reader, pk, action, target_id, form_class, options, refused, *, file_pk=None
):
    data = request.POST
    form = form_class(data, request.FILES, **options)
    confirming = action == "contact" and data.get("result") == Result.CONFIRMED
    relabelling = action == "decide" and data.get("outcome") == Outcome.RELABEL
    if (confirming or relabelling or action == "withdraw") and not refused and not form.is_valid():
        # Redraw current facts even when a field error prevented the service call.
        try:
            selectors.check_evidence(
                reader, data.get("shown"), pk, action, target_id, file_pk=file_pk, lock=False
            )
        except ValidationError as error:
            refused = error
    if getattr(refused, "code", None) == "changed":
        data = data.copy()
        data["shown"] = selectors.evidence(reader, pk, action, target_id, file_pk=file_pk)
        # A stale form cannot carry explicit reviews forward to changed facts.
        for name in ("reviewed_material", "cancel", "confirmation_id", "confirmed"):
            data.pop(name, None)
        if confirming:
            data.pop("result")
            if data.get("when") == forms.NOW:
                data.pop("when")
        form = form_class(data, request.FILES, **options)
        if confirming:
            form.fields["result"].error_messages["required"] = (
                "Check the current case and choose the result again. "
                "Relabelling needs the client's confirmation for these details."
            )
        if (confirming or relabelling) and selectors.receipt_history(reader, pk)["corrections"]:
            form.add_error(
                None,
                "Review the corrected received items on the case. Ask the client to confirm "
                "relabelling again if the conversation was before the latest correction.",
            )
    if refused:
        _errors(form, refused)
    return form


def _action_page(request, pk, action, target_id, *, refused=None):
    page = ACTIONS[action]
    with one_reading():
        reader = reading_account(request)
        facts = _case(reader, pk)
        context, form_class, options = _action_context(reader, facts, action, target_id)
        cancel_url = _case_url(pk, page.section)
        context.update(
            page_title=page.title,
            submit_label=page.title,
            multipart=action == "authorize",
            cancel_url=cancel_url,
            crumbs=[
                ("Cases", reverse("cases:list")),
                (facts.number, cancel_url),
                (page.title, None),
            ],
        )
        if not context.get("blocked"):
            if request.method == "POST":
                form = _posted_form(
                    request, reader, pk, action, target_id, form_class, options, refused
                )
            else:
                shown = selectors.evidence(reader, pk, action, target_id)
                form = form_class(initial={"shown": shown}, **options)
            context["form"] = form
        if request.method == "POST" and refused is None and context.get("form") and not form.errors:
            return reader, form
        response = render(request, "requisitions/action.html", context)
    access.note(request, AccessKind.RECORD, target=Case(pk=pk, patient_id=facts.patient_pk))
    return response


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def action_page(request, pk, action, target_id=None):
    drawn = _action_page(request, pk, action, target_id)
    if not isinstance(drawn, tuple):
        return drawn
    reader, form = drawn
    try:
        _save(action, reader, pk, target_id, form)
    except ValidationError as error:
        return _action_page(request, pk, action, target_id, refused=error)
    messages.success(request, ACTIONS[action].result)
    return redirect(_case_url(pk, ACTIONS[action].section))


def _withdrawal_page(request, pk, target_id, file_pk, *, refused=None):
    """Read the patient, file numbers and effect of withdrawal in the same snapshot."""
    with one_reading():
        reader = reading_account(request)
        facts = _case(reader, pk)
        if not may_withdraw(reader) or not may_view(reader):
            raise Http404("No such authorization.")
        oral = selectors.case_oral_request(reader, pk)
        if not oral or oral["pk"] != target_id:
            raise Http404("No such authorization.")
        file = _record_in(oral["files"], file_pk)
        active = []
        for number, row in enumerate(oral["files"], 1):
            row["label"] = f"Authorization {number}"
            if not row["withdrawn_at"]:
                active.append(row)
        blocked = None
        form = None
        if file["withdrawn_at"]:
            blocked = "This authorization was already withdrawn."
        elif facts.status == CANCELLED:
            blocked = "This case was cancelled. The authorization stays in its history."
        elif request.method == "POST":
            form = _posted_form(
                request,
                reader,
                pk,
                "withdraw",
                target_id,
                forms.WithdrawalForm,
                {},
                refused,
                file_pk=file_pk,
            )
            if refused is None and form.is_valid():
                return reader, form
        else:
            shown = selectors.evidence(reader, pk, "withdraw", target_id, file_pk=file_pk)
            form = forms.WithdrawalForm(initial={"shown": shown})

        back = _case_url(pk, ORAL_REQUEST)
        title = "Withdraw authorization"
        response = render(
            request,
            "requisitions/withdraw.html",
            {
                "page_title": title,
                "case": facts,
                "file": file,
                "remaining": [row["label"] for row in active if row["pk"] != file_pk],
                "form": form,
                "blocked": blocked,
                "cancel_url": back,
                "crumbs": [("Cases", reverse("cases:list")), (facts.number, back), (title, None)],
            },
        )
    access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return response


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def withdraw_authorization(request, pk, target_id, file_pk):
    drawn = _withdrawal_page(request, pk, target_id, file_pk)
    if not isinstance(drawn, tuple):
        return drawn
    reader, form = drawn
    try:
        withdraw_attachment(
            actor=reader,
            attachment_id=file_pk,
            reason=form.cleaned_data["reason"],
            shown=form.cleaned_data["shown"],
        )
    except Attachment.DoesNotExist as error:
        raise Http404("No such authorization.") from error
    except ValidationError as error:
        return _withdrawal_page(request, pk, target_id, file_pk, refused=error)
    messages.success(request, "Authorization withdrawn.")
    return redirect(_case_url(pk, ORAL_REQUEST))
