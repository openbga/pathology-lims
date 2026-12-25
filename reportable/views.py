"""The queue of reportable cases, for the staff who read diagnoses, and the lists behind it, for
supervisors (reportable.permissions, checked again by reportable.services). Each page is drawn from
one reading. The pages show case numbers, report numbers and the rules that matched: none names a
patient or shows report content. Opening an entry leaves an access record of its case."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from cases.days import laboratory_date
from cases.models import Case
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from external_systems.views import _save

from . import selectors, services
from .forms import (
    ListEditForm,
    ListFilter,
    ListForm,
    NotReportableForm,
    QueueFilter,
    ReportedForm,
    RetireForm,
    ReturnForm,
    RuleFilter,
    RulesForm,
)
from .models import ReportableRule, Status
from .permissions import can_keep_lists, require_list_keeper, require_worker

QUEUE, LISTS = "Reportable cases", "Reportable tumor lists"
QUEUE_COLUMNS = {
    "case": "case__number",
    "report": "version__number",
    "registry": "list__registry",
    "signed": "waiting_since",
}
LIST_COLUMNS = {
    "registry": "registry",
    "rules": "rules_active",
    "waiting": "waiting",
    "is_active": "is_active",
}
RULE_COLUMNS = {
    "value": "value",
    "kind": "kind",
    "system": "system__name",
    "is_active": "is_active",
}


def _refine(rows, cleaned):
    return rows.filter(selectors.STATUSES[cleaned.get("status") or ""][1])


# Shared with the dashboard figure (reportable.dashboard), so the two count the same rows.
QUEUE_FILTERS = {
    "form_class": QueueFilter,
    "search_fields": ("case__number",),
    "filter_fields": {"list": "list"},
    "refine": _refine,
}


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
@require_GET
def queue(request):
    with one_reading():
        reader = reading_account(request)
        return list_response(
            request,
            queryset=selectors.queue_of(reader),
            columns=QUEUE_COLUMNS,
            default_sort="signed",
            **QUEUE_FILTERS,
            present=selectors.with_labels,
            template="reportable/queue.html",
            title=QUEUE,
            placeholder="Case number",
            inline=("status", "list"),
            extra={"can_keep": can_keep_lists(reader), **menu_reading(request, reader)},
        )


def _found_entry(reader, pk):
    found = selectors.queue_of(reader).filter(pk=pk).first()
    if found is None:
        raise Http404("No such queue entry.")
    return selectors.with_labels([found])[0]


def _note(request, found):
    access.note(
        request,
        AccessKind.RECORD,
        target=Case(pk=found.case_id),
        patient_id=found.case.patient_id,
    )


def _entry_crumbs(found, *tail):
    number = found.case.number
    here = (number, reverse("reportable:entry", args=[found.pk]) if tail else None)
    return [(QUEUE, reverse("reportable:queue")), here, *tail]


@transaction.non_atomic_requests
@login_required
@require_GET
def entry(request, pk):
    with one_reading():
        reader = reading_account(request)
        found = _found_entry(reader, pk)
        context = {
            "page_title": f"Reportable case {found.case.number}",
            "crumbs": _entry_crumbs(found),
            "entry": found,
            "can_return": services.refusal(found) is None,
            "related": selectors.related(reader, found),
            "history": selectors.entry_history(found),
            **menu_reading(request, reader),
        }
    _note(request, found)
    return render(request, "reportable/entry.html", context)


def _entry_form(request, pk, *, title, form_class, call, done, refused, initial=None):
    """An outcome of one entry, or taking it back. `refused(entry)` says why it is not open."""
    require_worker(request.user)
    form = form_class(request.POST) if request.method == "POST" else None
    url = reverse("reportable:entry", args=[pk])

    def save(data):
        call(actor=request.user, entry_id=pk, **data)

    if form is not None and form.is_valid() and _save(form, save):
        messages.success(request, done)
        return redirect(url)
    with one_reading():
        reader = reading_account(request)
        found = _found_entry(reader, pk)
        if form is None and (why := refused(found)):
            messages.info(request, why)
            return redirect(url)
        context = {
            "page_title": title,
            "submit_label": title,
            "form": form or form_class(initial=initial),
            "entry": found,
            "crumbs": _entry_crumbs(found, (title, None)),
            "cancel_url": url,
            **menu_reading(request, reader),
        }
    _note(request, found)
    return render(request, "reportable/entry_form.html", context)


def _not_waiting(found):
    return None if found.status == Status.WAITING else services.NOT_WAITING


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def reported(request, pk):
    return _entry_form(
        request,
        pk,
        title="Record report",
        form_class=ReportedForm,
        call=services.record_reported,
        done="Report recorded.",
        refused=_not_waiting,
        initial={"reported_on": laboratory_date(timezone.now())},
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def not_reportable(request, pk):
    return _entry_form(
        request,
        pk,
        title="Record as not reportable",
        form_class=NotReportableForm,
        call=services.record_not_reportable,
        done="Recorded as not reportable.",
        refused=_not_waiting,
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def returned(request, pk):
    return _entry_form(
        request,
        pk,
        title="Return to queue",
        form_class=ReturnForm,
        call=services.return_to_queue,
        done="Returned to the queue.",
        refused=services.refusal,
    )


@transaction.non_atomic_requests
@login_required
@require_GET
def lists(request):
    with one_reading():
        reader = reading_account(request)
        return list_response(
            request,
            queryset=selectors.lists(reader),
            columns=LIST_COLUMNS,
            default_sort="registry",
            form_class=ListFilter,
            search_fields=("registry", "source"),
            template="reportable/lists.html",
            title=LISTS,
            placeholder="Registry or source",
            inline=("active",),
            extra=menu_reading(request, reader),
        )


def _found_list(reader, pk):
    found = selectors.lists(reader).filter(pk=pk).first()
    if found is None:
        raise Http404("No such list.")
    return found


def _list_crumbs(found, *tail):
    here = (found.registry, reverse("reportable:list", args=[found.pk]) if tail else None)
    return [(LISTS, reverse("reportable:lists")), here, *tail]


@transaction.non_atomic_requests
@login_required
@require_GET
def list_rules(request, pk):
    with one_reading():
        reader = reading_account(request)
        found = _found_list(reader, pk)
        return list_response(
            request,
            queryset=selectors.rules_of(reader, found),
            columns=RULE_COLUMNS,
            default_sort="value",
            form_class=RuleFilter,
            search_fields=("value", "system__name"),
            filter_fields={"kind": "kind"},
            template="reportable/list.html",
            title=found.registry,
            placeholder="Code or text",
            inline=("kind", "active"),
            extra={
                "object": found,
                "crumbs": _list_crumbs(found),
                "history": selectors.list_history(found),
                **menu_reading(request, reader),
            },
        )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def list_form(request, pk=None):
    require_list_keeper(request.user)
    form_class = ListForm if pk is None else ListEditForm
    form = form_class(request.POST) if request.method == "POST" else None
    saved = []

    def save(data):
        if pk is None:
            saved.append(services.create_list(actor=request.user, **data))
        else:
            saved.append(services.update_list(actor=request.user, list_id=pk, **data))

    if form is not None and form.is_valid() and _save(form, save):
        done = "List added. Add its rules next." if pk is None else "Changes recorded."
        messages.success(request, done)
        return redirect("reportable:list", pk=saved[0].pk)
    with one_reading():
        reader = reading_account(request)
        found = None if pk is None else _found_list(reader, pk)
        roles = menu_reading(request, reader)
    if form is None:
        form = form_class(
            initial={
                "registry": found.registry,
                "source": found.source,
                "is_active": found.is_active,
                "expected_revision": found.revision,
            }
            if found
            else None
        )
    elif (
        found is not None
        and form.data.get("expected_revision") != str(found.revision)
        and services.CHANGED not in form.non_field_errors()
    ):
        form.add_error(None, services.CHANGED)
    title = "Edit list" if found else "New list"
    lists_url = reverse("reportable:lists")
    context = {
        **roles,
        "page_title": title,
        "submit_label": "Save changes" if found else "Create list",
        "form": form,
        "crumbs": _list_crumbs(found, (title, None))
        if found
        else [(LISTS, lists_url), (title, None)],
        "cancel_url": reverse("reportable:list", args=[pk]) if found else lists_url,
    }
    return render(request, "reportable/list_form.html", context)


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def rules_add(request, pk):
    require_list_keeper(request.user)
    form = RulesForm(request.POST) if request.method == "POST" else None
    url = reverse("reportable:list", args=[pk])
    added = []

    def save(data):
        system = data["system"]
        added.extend(
            services.add_rules(
                actor=request.user,
                list_id=pk,
                kind=data["kind"],
                system_id=system.pk if system else None,
                values=data["values"],
            )
        )

    if form is not None and form.is_valid() and _save(form, save):
        messages.success(request, f"{len(added)} rule{'' if len(added) == 1 else 's'} added.")
        return redirect(url)
    with one_reading():
        reader = reading_account(request)
        found = _found_list(reader, pk)
        if form is None and not found.is_active:
            messages.info(request, services.LIST_RETIRED)
            return redirect(url)
        context = {
            "page_title": "Add rules",
            "submit_label": "Add rules",
            "form": form or RulesForm(),
            "crumbs": _list_crumbs(found, ("Add rules", None)),
            "cancel_url": url,
            **menu_reading(request, reader),
        }
        return render(request, "reportable/list_form.html", context)


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def rule_retire(request, pk):
    require_list_keeper(request.user)
    form = RetireForm(request.POST) if request.method == "POST" else None
    list_id = ReportableRule.objects.filter(pk=pk).values_list("list_id", flat=True).first()
    if list_id is None:
        raise Http404("No such rule.")
    url = reverse("reportable:list", args=[list_id])

    def save(data):
        services.retire_rule(actor=request.user, rule_id=pk, **data)

    if form is not None and form.is_valid() and _save(form, save):
        messages.success(request, "Rule retired.")
        return redirect(url)
    with one_reading():
        reader = reading_account(request)
        found = _found_list(reader, list_id)
        rule = selectors.rules_of(reader, found).get(pk=pk)
        if form is None and not rule.is_active:
            messages.info(request, services.RULE_RETIRED)
            return redirect(url)
        context = {
            "page_title": "Retire rule",
            "submit_label": "Retire rule",
            "form": form or RetireForm(),
            "rule": selectors.rule_label(rule),
            "crumbs": _list_crumbs(found, ("Retire rule", None)),
            "cancel_url": url,
            **menu_reading(request, reader),
        }
        return render(request, "reportable/rule_retire.html", context)
