"""Keeper-only authoring. Redraws and previews finish within a single authorized reading."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core.concurrency import one_reading, reading_account
from core.lists import return_list_params

from . import report_template_files as template_files
from . import report_templates as templates
from .forms import StatusFilter
from .models import ReportTemplate
from .permissions import require_catalog_keeper
from .report_template_forms import (
    RetireForm,
    TemplateFileForm,
    TemplateForm,
    TemplateImportForm,
)
from .report_template_views import LIST, _record_links
from .views import _contention, _errors


def _incomplete():
    return HttpResponseBadRequest(
        "This form is incomplete or could not be verified. Return to the form and review "
        "your entries. Nothing was saved."
    )


def _context(request, record, form, title):
    links = (
        _record_links(request, record.pk)
        if record
        else {"list_url": reverse(LIST, query=return_list_params(request, StatusFilter))}
    )
    return {
        **links,
        "cancel_url": links["detail_url" if record else "list_url"],
        "page_title": title,
        "record": record,
        "form": form,
    }


def _editor(request, record, form, preview):
    if not record:
        title, submit = "New report template", "Create report template"
    elif form.restoring:
        title = submit = "Restore report template"
    else:
        title, submit = "Edit report template", "Save changes"
    toc = [("template-heading", "Template details"), ("scope-heading", "Scope")]
    for n, section in enumerate(form.sections, 1):
        name = section.name.value().strip()
        label = f"{n}. {name}" if name else f"Section {n}"
        toc.append((f"section-{section.key}", label))
    if record:
        toc.append(("reason-heading", "Change record"))
    focus = "preview-heading" if preview else form.focus
    if form.errors:
        focus = next((name for name in form.fields if name in form.errors), None)
    if focus in form.fields:
        if "X-VR-Form" not in request.headers:
            form.fields[focus].widget.attrs["autofocus"] = True
        focus = form[focus].auto_id
    return render(
        request,
        "catalog/report_template_form.html",
        {
            **_context(request, record, form, title),
            "submit_label": submit,
            "preview": preview,
            "toc": toc if len(toc) >= 4 else (),
            "focus_id": focus,
            "native": "X-VR-Form" not in request.headers,
            "max_sections": templates.MAX_SECTIONS,
            "max_items": templates.MAX_ITEMS,
            "max_options": templates.MAX_OPTIONS,
            "max_references": templates.MAX_REFERENCES,
        },
    )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.non_atomic_requests
def form(request, pk=None):
    preview = None
    with one_reading():
        actor = reading_account(request)
        require_catalog_keeper(actor)
        record = get_object_or_404(ReportTemplate, pk=pk) if pk is not None else None
        post = request.POST if request.method == "POST" else None
        definition = None
        if post is None and record:
            definition = templates.frozen_template(templates.current_template(record))
        try:
            editor = TemplateForm(post, actor=actor, record=record, definition=definition)
        except signing.BadSignature:
            return _incomplete()
        edit = {"template_id": pk, "expected_revision": editor.version} if record else {}
        if editor.previewing and editor.is_valid():
            try:
                preview = templates.preview_template(actor=actor, **edit, **editor.proposal())
            except ValidationError as exc:
                editor.service_errors(exc)
    # Writes open their own READ COMMITTED transaction and recheck the account, scope and version.
    if editor.publishing and editor.is_valid():
        try:
            if record:
                saved = templates.update_template(
                    actor=actor, **edit, **editor.proposal(), reason=editor.cleaned_data["reason"]
                )
            else:
                saved = templates.create_template(actor=actor, **editor.proposal())
        except ValidationError as exc:
            editor.service_errors(exc)
        except DatabaseError as exc:
            _contention(editor, exc)
        else:
            messages.success(request, f"Report template saved as version {saved.revision}.")
            return redirect(_record_links(request, saved.pk)["detail_url"])
    return _editor(request, record, editor, preview)


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.non_atomic_requests
def retire(request, pk):
    with one_reading():
        actor = reading_account(request)
        require_catalog_keeper(actor)
        record = get_object_or_404(ReportTemplate, pk=pk)
        post = request.POST if request.method == "POST" else None
        try:
            editor = RetireForm(post, actor=actor, record=record)
        except signing.BadSignature:
            return _incomplete()
    context = _context(request, record, editor, "Retire report template")
    if record.is_active and editor.is_valid():
        try:
            templates.retire_template(
                actor=actor,
                template_id=pk,
                expected_revision=editor.version,
                reason=editor.cleaned_data["reason"],
            )
        except ValidationError as exc:
            if getattr(exc, "code", None) == "changed":
                editor.stale = True
            _errors(editor, exc)
        except DatabaseError as exc:
            _contention(editor, exc)
        else:
            messages.success(request, "Report template retired.")
            return redirect(context["detail_url"])
    context["unavailable"] = editor.stale or not record.is_active
    return render(request, "catalog/report_template_retire.html", context)


def _reviewed(actor, read, note=""):
    """Preview the file for this keeper: the confirmation form carries it signed."""
    preview = template_files.preview_import(actor=actor, read=read)
    form = TemplateImportForm(
        {"upload": template_files.sign(actor, preview), "note": note}, actor=actor
    )
    form.is_valid()
    return preview, form


def _import(actor, form):
    """The import, or the file shown again against the current lists with why nothing was
    imported. A file that no longer previews goes back to the file field."""
    read, reviewed = form.cleaned_data["read"], form.cleaned_data["reviewed"]
    note = form.cleaned_data["note"]
    try:
        return template_files.import_template(actor=actor, read=read, note=note, **reviewed), None
    except ValidationError as exc:
        refusal = exc.messages
    except DatabaseError as exc:
        _contention(form, exc)
        refusal = form.non_field_errors()
    with one_reading():
        try:
            preview, form = _reviewed(actor, read, note)
        except ValidationError as exc:
            return None, (None, TemplateFileForm.refused([*refusal, *exc.messages]))
    form.add_error(None, refusal)
    return None, (preview, form)


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.non_atomic_requests
def import_file(request):
    """Choose a file, review the template it holds, then import it whole or not at all."""
    preview = None
    confirming = request.method == "POST" and "upload" in request.POST
    with one_reading():
        actor = reading_account(request)
        require_catalog_keeper(actor)
        if confirming:
            form = TemplateImportForm(request.POST, actor=actor)
            if not form.is_valid() and "read" in form.cleaned_data:
                # Only the note is refused: review the verified file again, the note beside it.
                try:
                    preview, form = _reviewed(
                        actor, form.cleaned_data["read"], request.POST.get("note", "")
                    )
                except ValidationError as exc:
                    form = TemplateFileForm.refused(exc.messages)
            elif not form.is_valid():
                # The signed file could not be read back: choose it again.
                form = TemplateFileForm.refused(form.non_field_errors())
        elif request.method == "POST":
            form = TemplateFileForm(request.POST, request.FILES)
            if form.is_valid():
                try:
                    preview, form = _reviewed(actor, form.cleaned_data["file"])
                except ValidationError as exc:
                    form.add_error("file", exc.messages)
        else:
            form = TemplateFileForm()
    # The import opens its own READ COMMITTED transaction and rechecks the account and scope.
    if confirming and preview is None and isinstance(form, TemplateImportForm):
        saved, shown = _import(actor, form)
        if saved:
            messages.success(request, "Report template imported as version 1.")
            return redirect(_record_links(request, saved.pk)["detail_url"])
        preview, form = shown
    context = _context(request, None, form, "Import report template")
    context["preview"] = preview
    context["submit_label"] = "Import report template" if preview else "Preview import"
    return render(request, "catalog/report_template_import.html", context)
