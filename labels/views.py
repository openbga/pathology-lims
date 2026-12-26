"""Supervisor label layouts and the signed-in bench decision for issuing a PDF."""

from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import content_disposition_header
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from cases.models import Case
from cases.selectors import case_facts
from cases.status import is_closed
from core import access, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import _service_errors, menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information
from histology.permissions import can_cut, can_gross

from . import selectors, services
from .forms import LayoutForm, PrintForm
from .models import LabelKind
from .permissions import can_manage, require_printer
from .render import MAX_PAGES


def _kind(value):
    try:
        return LabelKind(value)
    except ValueError as error:
        raise Http404("No such label type.") from error


def _layout_url(kind):
    return reverse("labels:layout-detail", args=[kind])


def _print_url(pk, kind):
    return reverse("labels:print", args=[pk, kind])


@transaction.non_atomic_requests
@login_required
@require_safe
def layout_list(request):
    with one_reading():
        reader = reading_account(request)
        context = {
            "page_title": "Label layouts",
            "layouts": selectors.layouts(reader),
            **menu_reading(request, reader),
        }
    return render(request, "labels/layout_list.html", context)


@transaction.non_atomic_requests
@login_required
@require_safe
def layout_detail(request, kind):
    kind = _kind(kind)
    with one_reading():
        reader = reading_account(request)
        layout = selectors.layout_for(reader, kind)
        history = selectors.layout_history(reader, kind)
        context = {
            "page_title": f"{kind.label} label layout",
            "layout": layout,
            "history": [
                {
                    "title": f"Revision {row.revision}",
                    "stock": row.stock,
                    "barcode": row.get_barcode_display(),
                    "include_name": row.include_name,
                    "demonstration": row.is_demonstration,
                    "actor": row.actor,
                    "at": row.created_at,
                    "reason": row.reason,
                }
                for row in history
            ],
            "history_limit": selectors.HISTORY_LIMIT,
            **menu_reading(request, reader),
        }
    return render(request, "labels/layout_detail.html", context)


@transaction.non_atomic_requests
@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def layout_edit(request, kind):
    kind = _kind(kind)
    with one_reading():
        reader = reading_account(request)
        layout = selectors.layout_for(reader, kind)
        menu = menu_reading(request, reader)
    posted = request.method == "POST"
    settings = {
        key: getattr(layout, key) for key in ("width_mm", "height_mm", "barcode", "include_name")
    }
    form = LayoutForm(
        request.POST if posted else None, initial={**settings, "expected_revision": layout.revision}
    )
    changed = False
    if posted and form.is_valid():
        try:
            saved = services.save_layout(actor=reader, kind=kind, **form.cleaned_data)
        except ValidationError as exc:
            _service_errors(form, exc)
            changed = getattr(exc, "code", None) == "layout_changed"
        else:
            messages.success(
                request, f"{kind.label} label layout saved as revision {saved.revision}."
            )
            return redirect(_layout_url(kind))
    return render(
        request,
        "labels/layout_edit.html",
        {
            "page_title": f"{'Change' if layout.pk else 'Set'} {kind.label.lower()} label layout",
            "layout": layout,
            "form": form,
            "cancel_url": _layout_url(kind),
            "layout_changed": changed,
            **menu,
        },
    )


def _print_reading(request, pk, kind):
    reader = reading_account(request)
    require_printer(reader)
    facts = case_facts(reader, pk, records=True, clinical=True)
    if facts is None or (facts.clinical_workflow and kind != LabelKind.CONTAINER):
        raise Http404("No such case.")
    options = None
    if not is_closed(facts.status):
        options = selectors.label_options(reader, pk, kind)
    elif request.method != "POST":
        raise Http404("This case is closed.")
    return reader, facts, options


def _pdf_response(data, number, kind):
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = content_disposition_header(
        False, f"{number}-{kind}-labels.pdf"
    )
    response["Content-Length"] = str(len(data))
    response["Cache-Control"] = "private, no-store"
    response["Pragma"] = "no-cache"
    response["X-Content-Type-Options"] = "nosniff"
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


def _print_context(facts, options, kind, form, tokens, problem, *, bench, manager, menu):
    pk = facts.pk
    if bench == "cases":
        section_name, section_route = "Cases", "cases:list"
    elif bench == "microtomy":
        section_name, section_route = "Microtomy", "histology:microtomy"
    else:
        section_name, section_route = "Grossing", "histology:queue"
    from_slides = bench != "grossing"
    case_url = reverse("cases:detail", args=[pk])
    if facts.consultation_workflow or facts.clinical_workflow:
        bench_url, bench_page = case_url, "Case page"
    elif from_slides:
        bench_url, bench_page = reverse("histology:slides", args=[pk]), "Slides page"
    else:
        bench_url, bench_page = reverse("histology:case", args=[pk]), "Grossing page"
    url = _print_url(pk, kind)
    layout = options.layout if options else None
    return {
        "case": facts,
        "options": options,
        "page_title": f"{kind.label} labels · {facts.number}",
        "kind": kind,
        "nav_item": bench,
        "crumbs": [
            (section_name, reverse(section_route)),
            (facts.number, bench_url if options else case_url),
            (f"{kind.label} labels", None),
        ],
        "label_tabs": [
            {
                "label": f"{choice.label} labels",
                "url": _print_url(pk, choice),
                "current": choice == kind,
            }
            for choice in LabelKind
            # A clinical specimen has a container, and no cassettes or slides.
            if choice == LabelKind.CONTAINER or not facts.clinical_workflow
        ],
        "bench_url": bench_url,
        "bench_page": bench_page,
        "refresh_url": url,
        "post_url": f"{url}?{urlencode({'next': url})}" if layout and layout.include_name else url,
        "layout_url": _layout_url(kind) if manager else "",
        "form": form,
        "selected": tokens,
        "problem": problem,
        "can_submit": options
        and options.can_issue
        and any(item.pages <= MAX_PAGES for item in options.items),
        "max_pages": MAX_PAGES,
        "history_limit": selectors.HISTORY_LIMIT,
        **menu,
    }


@transaction.non_atomic_requests
@never_cache
@handles_patient_information
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def print_page(request, pk, kind):
    kind = _kind(kind)
    posted = request.method == "POST"
    form = PrintForm(request.POST) if posted else None
    tokens = request.POST.getlist("items") if posted else []
    failure = None
    if posted:
        # A successful issue rechecks the case and every selected item in its transaction.
        # Reading the case number first keeps the filename under the same bench access rules.
        with one_reading():
            reader = reading_account(request)
            require_printer(reader)
            facts = case_facts(reader, pk, records=True, clinical=True)
            if facts is None:
                raise Http404("No such case.")
        if not is_closed(facts.status) and form.is_valid():
            try:
                data = services.issue_labels(
                    request=request, case_id=pk, kind=kind, tokens=tokens, **form.cleaned_data
                )
            except services.ConfirmationRequired:
                return reveal_confirmation_views.ask(request)
            except ValidationError as exc:
                failure = exc
            else:
                return _pdf_response(data, facts.number, kind)

    with one_reading():
        reader, facts, options = _print_reading(request, pk, kind)
        if facts.gynecology_workflow or facts.consultation_workflow or facts.clinical_workflow:
            bench = "cases"
        elif can_cut(reader) and (kind == LabelKind.SLIDE or not can_gross(reader)):
            bench = "microtomy"
        else:
            bench = "grossing"
        manager = can_manage(reader)
        menu = menu_reading(request, reader)
    problem = ""
    if not posted:
        form = PrintForm(initial={"expected_revision": options.layout.revision})
    elif options:
        # Keep the reason. Clear the whole old selection if any choice changed, even when
        # it was another invalid field that prevented issuance.
        revision = options.layout.revision
        current = {item.token for item in options.items}
        stale = (
            not set(tokens) <= current
            or form.cleaned_data.get("expected_revision") != revision
            or getattr(failure, "code", None) in {"stale", "layout_changed"}
        )
        if stale:
            tokens = []
            form = PrintForm(
                {"expected_revision": revision, "reason": request.POST.get("reason", "")}
            )
            form.add_error(None, "Check the current print counts and select the labels again.")
        if failure is not None:
            _service_errors(form, failure)
            problem = failure.messages[0]
    context = _print_context(
        facts, options, kind, form, tokens, problem, bench=bench, manager=manager, menu=menu
    )
    access.note(request, AccessKind.RECORD, target=Case(pk=pk, patient_id=facts.patient_pk))
    return render(request, "labels/print.html", context)
