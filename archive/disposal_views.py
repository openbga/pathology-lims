"""The Disposals pages: the list of disposals, the blocks and slides due for disposal, authorizing a
disposal, one disposal with its items, recording that it was carried out and cancelling it.

Every staff role reads them. A holder of Can authorize disposal authorizes and cancels; filers
(archive.permissions.FILE_ROLES) record that a disposal was carried out. archive.disposals checks
each again on the account as the change holds it. A disposal's own pages leave an access record
for each case whose blocks or slides they list, as a box's page does; the lists and the form show
case numbers only, as the work lists do.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from accounts.roles import require_staff
from cases.days import laboratory_date
from catalog.views import _contention, _errors
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response, presented_page_of
from custody.material import valid_id

from . import disposals, selectors
from .due import due_cases
from .forms import (
    DisposalAuthorizeForm,
    DisposalCancelForm,
    DisposalFilter,
    DisposalRecordForm,
    DueFilter,
)
from .permissions import can_authorize_disposal, require_disposal_authorizer, require_filer
from .views import _note

TITLE = "Disposals"
DUE_TITLE = "Due for disposal"
COLUMNS = {
    "disposal": "pk",
    "authorized": "authorized_at",
    "disposed": "disposed_on",
    "items": "item_count",
}
DUE_COLUMNS = {"case": "number", "kept": "retain_until", "items": "count"}
NOTHING_DUE = "Nothing is due for disposal now."


def _today():
    return laboratory_date(timezone.now())


def _crumbs(*tail):
    return [("Archive", reverse("archive:boxes")), (TITLE, reverse("archive:disposals")), *tail]


def _disposal_crumbs(pk, *tail):
    return _crumbs((f"Disposal {pk}", reverse("archive:disposal", args=[pk])), *tail)


@transaction.non_atomic_requests
@login_required
@require_GET
def disposal_list(request):
    with one_reading():
        reader = reading_account(request)

        def refine(rows, cleaned):
            if status := cleaned.get("status"):
                rows = rows.filter(selectors.disposal_status(status))
            return rows

        def present(rows):
            return [
                {
                    "disposal": row,
                    "status": selectors.DISPOSAL_LABELS[selectors.disposal_status_of(row)],
                }
                for row in rows
            ]

        return list_response(
            request,
            queryset=selectors.disposals_of(reader),
            columns=COLUMNS,
            default_sort="-authorized",
            form_class=DisposalFilter,
            search_fields=("method",),
            refine=refine,
            template="archive/disposals.html",
            title=TITLE,
            placeholder="Method",
            inline=("status",),
            present=present,
            extra={
                "can_authorize": can_authorize_disposal(reader),
                **menu_reading(request, reader),
            },
        )


def _due_page(today):
    def page_of(cleaned, grid):
        rows = due_cases(today) if cleaned is not None else []
        if query := (cleaned or {}).get("q"):
            rows = [row for row in rows if query.upper() in row.number.upper()]
        key = grid.sort.removeprefix("-")
        order = {
            "case": lambda row: row.number,
            "kept": lambda row: (row.retain_until, row.number),
            "items": lambda row: (len(row.items), row.number),
        }[key]
        rows = sorted(rows, key=order, reverse=grid.sort.startswith("-"))
        page = Paginator(rows, grid.per_page).get_page(grid.page_number)
        return presented_page_of(
            page.object_list, number=page.number, count=page.paginator.count, per_page=grid.per_page
        )

    return page_of


@transaction.non_atomic_requests
@login_required
@require_GET
def due_list(request):
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        return list_response(
            request,
            page_of=_due_page(_today()),
            columns=DUE_COLUMNS,
            default_sort="kept",
            form_class=DueFilter,
            template="archive/disposal_due.html",
            title=DUE_TITLE,
            placeholder="Case number",
            extra={
                "can_authorize": can_authorize_disposal(reader),
                "crumbs": _crumbs((DUE_TITLE, None)),
                **menu_reading(request, reader),
            },
        )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def disposal_authorize(request):
    require_disposal_authorizer(request.user)
    with one_reading():
        reader = reading_account(request)
        require_disposal_authorizer(reader)
        due = due_cases(_today())[: disposals.MAX_CASES]
        roles = menu_reading(request, reader)
    form = DisposalAuthorizeForm(request.POST if request.method == "POST" else None, due=due)
    if request.method == "POST" and form.is_valid():
        try:
            disposal = disposals.authorize_disposal(
                actor=request.user,
                case_ids=form.cleaned_data["cases"],
                method=form.cleaned_data["method"],
            )
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            count = disposal.items.count()
            messages.success(
                request,
                f"Disposal {disposal.pk} authorized for {count} item{'' if count == 1 else 's'}.",
            )
            return redirect("archive:disposal", pk=disposal.pk)
    title = "Authorize disposal"
    return render(
        request,
        "archive/disposal_authorize.html",
        {
            **roles,
            "page_title": title,
            "submit_label": title,
            "form": form if due or form.is_bound else None,
            "blocked": "" if due else NOTHING_DUE,
            "more": len(due) == disposals.MAX_CASES,
            "max_cases": disposals.MAX_CASES,
            "crumbs": _crumbs((title, None)),
            "cancel_url": reverse("archive:disposals"),
        },
    )


def _disposal_page(reader, pk):
    if not valid_id(pk):
        raise Http404
    try:
        return selectors.disposal_page(reader, pk)
    except selectors.Disposal.DoesNotExist:
        raise Http404 from None


@transaction.non_atomic_requests
@login_required
@require_GET
def disposal(request, pk):
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        page = _disposal_page(reader, pk)
        roles = menu_reading(request, reader)
    _note(request, [row.item for row in page.rows])
    return render(
        request,
        "archive/disposal.html",
        {
            **roles,
            "page_title": f"Disposal {page.disposal.pk}",
            "page": page,
            "disposal": page.disposal,
            "crumbs": _crumbs((f"Disposal {page.disposal.pk}", None)),
        },
    )


def _action(request, pk, *, require, form_class, title, call, done, initial=None):
    """An action form on one disposal: shown while it is authorized, else why it is not."""
    require(request.user)
    if not valid_id(pk):
        raise Http404
    form = form_class(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            call(form.cleaned_data)
        except ValidationError as exc:
            if disposals.DISPOSAL_MISSING in exc.messages:
                raise Http404 from None
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, done)
            return redirect("archive:disposal", pk=pk)
    with one_reading():
        reader = reading_account(request)
        require(reader)
        page = _disposal_page(reader, pk)
        roles = menu_reading(request, reader)
    blocked = {
        selectors.D_CANCELLED: disposals.IS_CANCELLED,
        selectors.D_DISPOSED: disposals.IS_RECORDED,
    }.get(page.status, "")
    if not form.is_bound:
        form = form_class(initial={"expected_revision": page.disposal.revision, **(initial or {})})
    elif form.data.get("expected_revision") != str(page.disposal.revision):
        if disposals.DISPOSAL_CHANGED not in form.non_field_errors():
            form.add_error(None, disposals.DISPOSAL_CHANGED)
    _note(request, [row.item for row in page.rows])
    return render(
        request,
        "archive/disposal_form.html",
        {
            **roles,
            "page_title": title,
            "submit_label": title,
            "form": form if form.is_bound or not blocked else None,
            "blocked": blocked,
            "page": page,
            "disposal": page.disposal,
            "cancel_url": reverse("archive:disposal", args=[pk]),
            "crumbs": _disposal_crumbs(pk, (title, None)),
        },
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def disposal_record(request, pk):
    return _action(
        request,
        pk,
        require=require_filer,
        form_class=DisposalRecordForm,
        title="Record disposal",
        call=lambda data: disposals.record_disposal(actor=request.user, disposal_id=pk, **data),
        done="Disposal recorded. Its blocks and slides are marked disposed of.",
        initial={"disposed_on": _today()},
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def disposal_cancel(request, pk):
    return _action(
        request,
        pk,
        require=require_disposal_authorizer,
        form_class=DisposalCancelForm,
        title="Cancel disposal",
        call=lambda data: disposals.cancel_disposal(actor=request.user, disposal_id=pk, **data),
        done="Disposal cancelled. Its blocks and slides can be authorized again.",
    )
