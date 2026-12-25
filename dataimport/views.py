"""Import and export: the kinds of file, one page to import each, and their downloads. Each kind is
open to the staff who keep its records (dataimport.kinds, checked again by its services)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe

from cases.days import laboratory_date
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading

from . import importing
from .forms import FileForm, ImportForm
from .kinds import BY_SLUG, allowed_kinds

TITLE = "Import and export"


def _reader(request, slug):
    """The signed-in account in this reading and the kind it may import and export."""
    reader = reading_account(request)
    if not allowed_kinds(reader):
        raise PermissionDenied("Your role does not permit this action.")
    kind = BY_SLUG.get(slug)
    if kind is None:
        raise Http404
    kind.require(reader)
    return reader, kind


@login_required
@require_safe
@transaction.non_atomic_requests
def index(request):
    with one_reading():
        reader = reading_account(request)
        kinds = allowed_kinds(reader)
        if not kinds:
            raise PermissionDenied("Your role does not permit this action.")
        rows = []
        for kind in kinds:
            records, left_out = kind.records()
            rows.append({"kind": kind, "records": len(records), "left_out": left_out})
        context = {"page_title": TITLE, "rows": rows, **menu_reading(request, reader)}
    return render(request, "dataimport/index.html", context)


def _download(body, name):
    response = HttpResponse(body, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_safe
@transaction.non_atomic_requests
def export(request, kind):
    with one_reading():
        _, kind = _reader(request, kind)
        body = importing.export_file(kind)
        day = laboratory_date(timezone.now())
    return _download(body, f"{kind.slug}-{day:%Y%m%d}")


@login_required
@require_safe
@transaction.non_atomic_requests
def example(request, kind):
    with one_reading():
        _, kind = _reader(request, kind)
    return _download(importing.example_file(kind), f"{kind.slug}-example")


def _review(actor, plan, reason=""):
    """The confirmation of a preview, or None when there is nothing to confirm."""
    if plan.failed or not plan.changes_anything:
        return None
    return ImportForm(
        initial={"upload": importing.sign(actor, plan), "reason": reason},
        needs_reason=bool(plan.updated),
    )


def _confirm(request, actor, kind):
    """(imported plan, plan to review, form, why nothing was imported)."""
    try:
        file, outcome, needs_reason = importing.unsign(actor, kind, request.POST.get("upload", ""))
        form = ImportForm(request.POST, needs_reason=needs_reason)
        if not form.is_valid():
            plan = importing.preview(kind, actor=actor, file=file)
            if plan.outcome != outcome:
                return None, plan, _review(actor, plan), importing.DIFFERENT
            return None, plan, form, ""
        reason = form.cleaned_data.get("reason", "")
        plan = importing.import_file(kind, actor=actor, file=file, outcome=outcome, reason=reason)
        return plan, None, None, ""
    except importing.Refused as refused:
        return None, refused.plan, _review(actor, refused.plan, reason), refused.message
    except ValidationError as exc:
        return None, None, FileForm(), " ".join(exc.messages)


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.non_atomic_requests  # the preview and the import each open their own transaction
def upload(request, kind):
    """Choose a file, review what it would do, then import all of it or none."""
    with one_reading():
        actor, kind = _reader(request, kind)
        menu = menu_reading(request, actor)
    plan, refusal, form = None, "", FileForm()
    if request.method == "POST" and "upload" in request.POST:
        done, plan, form, refusal = _confirm(request, actor, kind)
        if done:
            messages.success(
                request,
                f"{kind.title} imported: {done.created} added, {done.updated} changed and "
                f"{done.unchanged} already the same.",
            )
            return redirect(kind.list_route)
    elif request.method == "POST":
        form = FileForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                plan = importing.preview(kind, actor=actor, file=form.cleaned_data["file"])
            except ValidationError as exc:
                form.add_error("file", exc.messages)
            else:
                form = _review(actor, plan)
    return render(
        request,
        "dataimport/upload.html",
        {
            **menu,
            "page_title": f"Import {kind.title.lower()}",
            "kind": kind,
            "plan": plan,
            "form": form,
            "refusal": refusal,
            "no_reason": form is not None and "reason" not in form.fields,
            "index_url": reverse("dataimport:index"),
        },
    )
