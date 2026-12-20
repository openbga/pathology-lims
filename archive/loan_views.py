"""The Loans and retrievals pages: the list, a new retrieval request, one loan with its items and
the scan that sends an item out, recording the loan, cancelling the request and recording a return.

Every staff role reads them; archive.permissions.FILE_ROLES change them, checked again in
archive.loans on the account as the change holds it. A loan's own pages leave an access record for
its case, as the archive's pages do; the list shows case numbers only, as the work lists do.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from accounts.roles import require_staff
from cases.days import laboratory_date
from cases.models import Case
from catalog.views import CONTENTION, _contention, _errors
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from custody.material import valid_id
from stations.views import CAMERA_POLICY

from . import loans, selectors
from .forms import AuthorizeForm, CancelForm, RequestForm, ReturnForm, ScanForm
from .loan_queues import loan_filters
from .models import LoanItem
from .permissions import can_file, require_filer
from .views import _problem, _scan_field

TITLE = "Loans and retrievals"
COLUMNS = {
    "loan": "pk",
    "case": "case__number",
    "requested": "requested_at",
    "needed": "needed_by",
    "due": "due_on",
    "priority": "case__priority__position",
}


def _today():
    return laboratory_date(timezone.now())


def _crumbs(*tail):
    return [("Archive", reverse("archive:boxes")), (TITLE, reverse("archive:loans")), *tail]


def _loan_crumbs(loan_id, *tail):
    return _crumbs((f"Loan {loan_id}", reverse("archive:loan", args=[loan_id])), *tail)


def _note(request, page):
    access.note(
        request, AccessKind.RECORD, target=Case(pk=page.loan.case_id), patient_id=page.patient_id
    )


@transaction.non_atomic_requests
@login_required
@require_GET
def loan_list(request):
    with one_reading():
        reader = reading_account(request)
        today = _today()

        def present(rows):
            return [
                {"loan": loan, "status": selectors.STATUS_LABELS[selectors.status_of(loan, today)]}
                for loan in rows
            ]

        return list_response(
            request,
            queryset=selectors.loans_of(reader).select_related("case__priority"),
            columns=COLUMNS,
            default_sort="-requested",
            template="archive/loans.html",
            title=TITLE,
            placeholder="Case number",
            inline=("status", "ahead"),
            present=present,
            extra={
                "can_file": can_file(reader),
                "today": today,
                **menu_reading(request, reader),
            },
            **loan_filters(today),
        )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def loan_create(request):
    require_filer(request.user)
    form = RequestForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            loan = loans.request_loan(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, f"Retrieval request recorded as loan {loan.pk}.")
            return redirect("archive:loan", pk=loan.pk)
    with one_reading():
        reader = reading_account(request)
        require_filer(reader)
        roles = menu_reading(request, reader)
    title = "New request"
    return render(
        request,
        "core/record_form.html",
        {
            **roles,
            "page_title": title,
            "submit_label": "Record request",
            "form": form,
            "crumbs": _crumbs((title, None)),
            "cancel_url": reverse("archive:loans"),
        },
    )


def _loan_page(reader, pk):
    if not valid_id(pk):
        raise Http404
    try:
        return selectors.loan_page(reader, pk, _today())
    except selectors.Loan.DoesNotExist:
        raise Http404 from None


def _changes(request, pk, call, form, done, then=None):
    """Run a change from a bound, valid form; the redirect once done (to `then()`, else the loan's
    page), None when refused."""
    try:
        call()
    except ValidationError as exc:
        if loans.LOAN_MISSING in exc.messages:
            raise Http404 from None
        _errors(form, exc)
    except DatabaseError as exc:
        _contention(form, exc)
    else:
        messages.success(request, done)
        return redirect(then() if then else reverse("archive:loan", args=[pk]))
    return None


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def loan(request, pk):
    """One loan; filers scan items out on it here once it is recorded."""
    problem = ""
    if request.method == "POST":
        require_filer(request.user)
        posted = ScanForm(request.POST)
        if len(request.POST.getlist("identifier")) != 1 or not posted.is_valid():
            problem = loans.UNKNOWN
        else:
            identifier = request.POST["identifier"]
            try:
                row = loans.send_item(actor=request.user, loan_id=pk, identifier=identifier)
            except ValidationError as exc:
                if loans.LOAN_MISSING in exc.messages:
                    raise Http404 from None
                problem = _problem(exc)
            except DatabaseError as exc:
                if getattr(exc.__cause__, "sqlstate", None) not in CONTENTION:
                    raise
                problem = "The item changed meanwhile. Scan it again."
            else:
                messages.success(request, f"{identifier.strip()} sent out on loan {row.loan_id}.")
                return redirect("archive:loan", pk=pk)
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        page = _loan_page(reader, pk)
        roles = menu_reading(request, reader)
    form = _scan_field(ScanForm(), problem) if page.can_send else None
    _note(request, page)
    response = render(
        request,
        "archive/loan.html",
        {
            **roles,
            "page_title": f"Loan {page.loan.pk}",
            "page": page,
            "loan": page.loan,
            "form": form,
            "problem": problem,
            "today": _today(),
            "crumbs": _crumbs((f"Loan {page.loan.pk}", None)),
        },
    )
    if form is not None:
        response["Permissions-Policy"] = CAMERA_POLICY
    return response


def _action(
    request, pk, *, form_class, title, submit, template, blocked_when, call, done, then=None
):
    """An action form on one loan: shown while `blocked_when(page)` is blank, else that reason."""
    require_filer(request.user)
    if not valid_id(pk):
        raise Http404
    form = form_class(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        if redirected := _changes(
            request, pk, lambda: call(form.cleaned_data), form, done(form.cleaned_data), then
        ):
            return redirected
    with one_reading():
        reader = reading_account(request)
        require_filer(reader)
        page = _loan_page(reader, pk)
        roles = menu_reading(request, reader)
    blocked = blocked_when(page)
    if not form.is_bound and "expected_revision" in form.fields:
        form = form_class(initial={"expected_revision": page.loan.revision})
    elif form.is_bound and form.data.get("expected_revision") not in (
        None,
        str(page.loan.revision),
    ):
        if loans.LOAN_CHANGED not in form.non_field_errors():
            form.add_error(None, loans.LOAN_CHANGED)
    if form.is_bound and "identifier" in form.errors:
        # A refused scan leaves the field empty for the next one, as the send form does.
        form.data = form.data.copy()
        form.data["identifier"] = ""
    _note(request, page)
    response = render(
        request,
        template,
        {
            **roles,
            "page_title": title,
            "submit_label": submit,
            "form": form if form.is_bound or not blocked else None,
            "blocked": blocked,
            "page": page,
            "loan": page.loan,
            "cancel_url": reverse("archive:loan", args=[pk]),
            "crumbs": _loan_crumbs(pk, (title, None)),
        },
    )
    if template == "archive/loan_return_form.html":
        response["Permissions-Policy"] = CAMERA_POLICY
    return response


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def loan_authorize(request, pk):
    def blocked(page):
        if page.loan.cancelled_at is not None:
            return loans.IS_CANCELLED
        if page.loan.authorized_at is not None:
            return loans.ALREADY_AUTHORIZED
        if page.case_cancelled:
            return loans.CASE_CANCELLED.format(number=page.case_number)
        return ""

    return _action(
        request,
        pk,
        form_class=AuthorizeForm,
        title="Record loan",
        submit="Record loan",
        template="archive/loan_form.html",
        blocked_when=blocked,
        call=lambda data: loans.authorize_loan(actor=request.user, loan_id=pk, **data),
        done=lambda data: "Loan recorded. Scan each block or slide out on it.",
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def loan_cancel(request, pk):
    def blocked(page):
        if page.loan.cancelled_at is not None:
            return loans.IS_CANCELLED
        return loans.ITEMS_SENT if page.rows else ""

    return _action(
        request,
        pk,
        form_class=CancelForm,
        title="Cancel request",
        submit="Cancel request",
        template="archive/loan_form.html",
        blocked_when=blocked,
        call=lambda data: loans.cancel_loan(actor=request.user, loan_id=pk, **data),
        done=lambda data: "Request cancelled.",
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def loan_return(request, pk):
    def blocked(page):
        return "" if page.out else "Nothing is out on this loan."

    return _action(
        request,
        pk,
        form_class=ReturnForm,
        title="Record return",
        submit="Record return",
        template="archive/loan_return_form.html",
        blocked_when=blocked,
        call=lambda data: loans.return_item(actor=request.user, loan_id=pk, **data),
        done=lambda data: f"{data['identifier'].strip()} returned.",
        # Back to the form while something is still out, so the next item can be scanned.
        then=lambda: reverse(
            "archive:loan-return"
            if LoanItem.objects.filter(loan_id=pk, returned_at__isnull=True).exists()
            else "archive:loan",
            args=[pk],
        ),
    )
