"""The Archive pages: the boxes, one box with its contents, filing by scan, moving a box, removing
an item, and finding where a block or slide is filed.

Every staff role reads them; archive.permissions.FILE_ROLES change them, checked again in
archive.services on the account as the change holds it. Each case whose material a page shows
leaves an access record, as the bench pages do."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from accounts.roles import require_staff
from cases.models import Case
from catalog.views import CONTENTION, _contention, _errors
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from custody.material import valid_id
from stations.identifiers import resolve
from stations.views import CAMERA_POLICY

from . import selectors, services
from .forms import BoxFilter, BoxForm, MoveForm, RemoveForm, ScanForm
from .models import Box, Filing
from .permissions import can_file, require_filer

TITLE = "Archive"
COLUMNS = {
    "code": "code",
    "room": "room",
    "cabinet": "cabinet",
    "drawer": "drawer",
    "items": "items",
}


def _note(request, items):
    patients = {}
    for item in items:
        patients.setdefault(item.case_id, item.patient_id)
    for case_id, patient_id in sorted(patients.items()):
        access.note(request, AccessKind.RECORD, target=Case(pk=case_id), patient_id=patient_id)


def _scan_field(form, problem):
    """Associate a refusal with the empty field, so a keyboard user hears it on autofocus."""
    if problem:
        attrs = form.fields["identifier"].widget.attrs
        attrs["aria-describedby"] = "scan-result id_identifier_helptext"
        attrs["aria-invalid"] = "true"
    return form


def _problem(exc):
    if hasattr(exc, "error_dict"):
        return " ".join(text for texts in exc.message_dict.values() for text in texts)
    return " ".join(exc.messages)


@transaction.non_atomic_requests
@login_required
@require_GET
def boxes(request):
    with one_reading():
        reader = reading_account(request)
        return list_response(
            request,
            queryset=selectors.boxes(reader),
            columns=COLUMNS,
            default_sort="code",
            form_class=BoxFilter,
            search_fields=("code", "room", "cabinet", "drawer"),
            template="archive/boxes.html",
            title=TITLE,
            placeholder="Search by box code, room, cabinet or drawer",
            extra={"can_file": can_file(reader), **menu_reading(request, reader)},
        )


def _crumbs(*tail):
    return [(TITLE, reverse("archive:boxes")), *tail]


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def box_create(request):
    require_filer(request.user)
    form = BoxForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            box = services.create_box(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, f"Box {box.code} added.")
            return redirect("archive:box", pk=box.pk)
    with one_reading():
        reader = reading_account(request)
        require_filer(reader)
        roles = menu_reading(request, reader)
    title = "New box"
    return render(
        request,
        "core/record_form.html",
        {
            **roles,
            "page_title": title,
            "submit_label": "Create box",
            "form": form,
            "keep": "archive-box-new",
            "crumbs": _crumbs((title, None)),
            "cancel_url": reverse("archive:boxes"),
        },
    )


def _box_page(reader, pk):
    if not valid_id(pk):
        raise Http404
    try:
        return selectors.box_page(reader, pk)
    except Box.DoesNotExist:
        raise Http404 from None


def _filed_message(request, filed):
    code = filed.filing.box.code if filed.already else None
    if filed.already:
        messages.info(request, f"{filed.identifier} is already filed in box {code}.")
    elif filed.moved_from:
        messages.success(request, f"{filed.identifier} moved from box {filed.moved_from}.")
    else:
        messages.success(request, f"{filed.identifier} filed.")


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def box(request, pk):
    problem = identifier = ""
    if request.method == "POST":
        require_filer(request.user)
        posted = ScanForm(request.POST)
        identifier = request.POST.get("identifier", "")
        if len(request.POST.getlist("identifier")) != 1 or not posted.is_valid():
            problem = services.UNKNOWN
        else:
            try:
                filed = services.file_item(actor=request.user, box_id=pk, identifier=identifier)
            except ValidationError as exc:
                if services.BOX_MISSING in exc.messages:
                    raise Http404 from None
                problem = _problem(exc)
            except DatabaseError as exc:
                if getattr(exc.__cause__, "sqlstate", None) not in CONTENTION:
                    raise
                problem = "The item changed meanwhile. Scan it again."
            else:
                _filed_message(request, filed)
                return redirect("archive:box", pk=pk)
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        page = _box_page(reader, pk)
        roles = menu_reading(request, reader)
        # A refusal can state a fact about the scanned item's case: note that case too.
        single = len(request.POST.getlist("identifier")) == 1
        scanned = resolve(reader, identifier.strip()) if problem and single else None
    form = _scan_field(ScanForm(), problem) if page.can_file else None
    _note(request, [*page.items, *([scanned] if scanned else [])])
    response = render(
        request,
        "archive/box.html",
        {
            **roles,
            "page_title": f"Box {page.box.code}",
            "page": page,
            "box": page.box,
            "form": form,
            "problem": problem,
            "crumbs": _crumbs((f"Box {page.box.code}", None)),
        },
    )
    if form is not None:
        response["Permissions-Policy"] = CAMERA_POLICY
    return response


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def box_move(request, pk):
    require_filer(request.user)
    if not valid_id(pk):
        raise Http404
    form = MoveForm(request.POST if request.method == "POST" else None)
    back = reverse("archive:box", args=[pk])
    if request.method == "POST" and form.is_valid():
        try:
            services.move_box(actor=request.user, box_id=pk, **form.cleaned_data)
        except ValidationError as exc:
            if services.BOX_MISSING in exc.messages:
                raise Http404 from None
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, "Box moved. Everything filed in it moved with it.")
            return redirect(back)
    with one_reading():
        reader = reading_account(request)
        require_filer(reader)
        found = Box.objects.filter(pk=pk).first()
        roles = menu_reading(request, reader)
    if found is None:
        raise Http404
    if not form.is_bound:
        form = MoveForm(
            initial={
                "expected_revision": found.revision,
                "room": found.room,
                "cabinet": found.cabinet,
                "drawer": found.drawer,
            }
        )
    elif form.data.get("expected_revision") not in (None, "", str(found.revision)):
        if services.BOX_CHANGED not in form.non_field_errors():
            form.add_error(None, services.BOX_CHANGED)
    title = "Move box"
    return render(
        request,
        "archive/move_form.html",
        {
            **roles,
            "page_title": title,
            "submit_label": title,
            "form": form,
            "box": found,
            "cancel_url": back,
            "crumbs": _crumbs((f"Box {found.code}", back), (title, None)),
        },
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def remove(request, pk, filing_id):
    require_filer(request.user)
    if not valid_id(pk) or not valid_id(filing_id):
        raise Http404
    form = RemoveForm(request.POST if request.method == "POST" else None)
    back = reverse("archive:box", args=[pk])
    if request.method == "POST" and form.is_valid():
        try:
            services.remove_item(
                actor=request.user, box_id=pk, filing_id=filing_id, **form.cleaned_data
            )
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, "Item removed from the box.")
            return redirect(back)
    with one_reading():
        reader = reading_account(request)
        require_filer(reader)
        filing = Filing.objects.select_related("box").filter(pk=filing_id, box_id=pk).first()
        if filing is None:
            raise Http404
        item = selectors.items_of([filing])[filing.pk]
        roles = menu_reading(request, reader)
    blocked = "" if filing.is_open else "This item is no longer in this box."
    if not blocked and selectors.on_loan(
        [filing.block_id] if filing.block_id else [], [filing.slide_id] if filing.slide_id else []
    ):
        blocked = services.LENT
    _note(request, [item])
    title = "Remove from box"
    return render(
        request,
        "archive/remove_form.html",
        {
            **roles,
            "page_title": title,
            "submit_label": title,
            "form": form if form.is_bound or not blocked else None,
            "blocked": blocked,
            "box": filing.box,
            "item": item,
            "cancel_url": back,
            "crumbs": _crumbs((f"Box {filing.box.code}", back), (title, None)),
        },
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def find(request):
    require_staff(request.user)
    found = None
    problem = ""
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        if request.method == "POST":
            posted = ScanForm(request.POST)
            if len(request.POST.getlist("identifier")) == 1 and posted.is_valid():
                found = selectors.find(reader, posted.cleaned_data["identifier"].strip())
            if found is None:
                problem = "No case, part, block or slide found. Scan the full identifier again."
        roles = menu_reading(request, reader)
    if found is not None:
        access.note(
            request, AccessKind.RECORD, target=Case(pk=found.case_id), patient_id=found.patient_id
        )
    response = render(
        request,
        "archive/find.html",
        {
            **roles,
            "page_title": "Find in archive",
            "form": _scan_field(ScanForm(), problem),
            "found": found,
            "problem": problem,
            "crumbs": _crumbs(("Find in archive", None)),
        },
    )
    response["Permissions-Policy"] = CAMERA_POLICY
    return response
