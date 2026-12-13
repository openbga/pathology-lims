"""Open a record by label or check its identity against selected work at the bench."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from accounts.roles import require_staff
from cases.closing import redirect_if_closed, refuses_closed
from cases.models import Case
from cases.selectors import case_records
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information
from core.security_headers import DEFAULT_PERMISSIONS_POLICY

from . import selectors, services, submissions
from .forms import CheckForm, EvidenceForm, ScanForm
from .models import Kind, Outcome, Station

CAMERA_POLICY = DEFAULT_PERMISSIONS_POLICY.replace("camera=()", "camera=(self)")
UNKNOWN = "No record found. Scan the full identifier again."
RETRY = "This form is out of date. Check the current identifiers and try again."
BENCH = {
    Station.GROSSING: ("Grossing page", "histology:case"),
    Station.EMBEDDING: ("Slides page", "histology:slides"),
    Station.MICROTOMY: ("Slides page", "histology:slides"),
    Station.STAINING: ("Staining and checking", "histology:staining-case"),
    Station.ASSEMBLY: ("Staining and checking", "histology:staining-case"),
}


def _display(request, *, token, problem="", result=None, page=None, **context):
    # Never draw the bound form, including on failure. Associate the result with the new field
    # so a keyboard user hears it on autofocus after a full-page POST.
    form_type = CheckForm if page else ScanForm
    form = form_type(initial={"token": token}) if token else None
    if form and page:
        form.show_locations(page.locations)
    if form and (problem or result):
        attrs = form.fields["identifier"].widget.attrs
        attrs["aria-describedby"] = "scan-result id_identifier_helptext"
        if problem or result.outcome == Outcome.MISMATCH:
            attrs["aria-invalid"] = "true"
    response = render(
        request,
        "stations/workspace.html",
        {**context, "form": form, "page": page, "problem": problem, "result": result},
    )
    if form:
        response["Permissions-Policy"] = CAMERA_POLICY
    return response


def _open(item):
    if item.kind == Kind.CASE or (item.cancelled and item.kind != Kind.PART):
        return redirect("cases:detail", pk=item.case_id)
    route = {
        Kind.PART: "cases:detail",
        Kind.BLOCK: "histology:case",
        Kind.SLIDE: "histology:slides",
    }
    return redirect(
        reverse(route[item.kind], args=[item.case_id], fragment=f"{item.kind}-{item.pk}")
    )


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def scan(request):
    require_staff(request.user)
    problem = ""
    if request.method == "POST":
        try:
            result = services.lookup(actor=request.user, **ScanForm(request.POST).submission())
        except ValidationError:
            problem = RETRY
        else:
            if result.outcome == Outcome.FOUND:
                return _open(result.item)
            problem = UNKNOWN
    with one_reading():
        user = reading_account(request)
        token = selectors.lookup_token(user)
        roles = menu_reading(request, user)
    return _display(request, page_title="Scan", token=token, problem=problem, **roles)


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def check(request, case_id, station, kind, item_id):
    try:
        # Check the station role and key bounds before the common case closure check.
        submissions.selection(request.user, station, case_id, kind, item_id)
        shown = []
        response = _check(request, case_id, shown, station=station, kind=kind, item_id=item_id)
    except Case.DoesNotExist:
        raise Http404 from None
    # refuses_closed can replace the entire page after a POST. A redirect must not record
    # access to a mismatch partner that was never shown.
    if response.status_code == 200:
        for item in shown:
            access.note(
                request, AccessKind.RECORD, target=Case(pk=item.case_id), patient_id=item.patient_id
            )
    return response


@refuses_closed(check_cancelled_on_redraw=True)
def _check(request, pk, shown, **scope):
    scope["case_id"] = pk
    result = None
    problem = ""
    if request.method == "POST":
        try:
            if "action" in request.POST:
                if (
                    scope["station"] != Station.ASSEMBLY
                    or request.POST.getlist("action") != ["start"]
                    or "identifier" in request.POST
                    or "location_id" in request.POST
                ):
                    raise ValidationError(submissions.INVALID)
                services.start_inventory(
                    actor=request.user, case_id=pk, token=EvidenceForm(request.POST).evidence()
                )
                response = redirect("stations:check", **scope)
                response.vr_case_post_saved = True
                return response
            result = services.verify(
                actor=request.user, **scope, **CheckForm(request.POST).submission()
            )
        except ValidationError as exc:
            if getattr(exc, "code", None) == "closed":
                return _unavailable(request, pk)
            problem = RETRY

    with one_reading():
        user = reading_account(request)
        try:
            page = selectors.workspace(
                user, **scope, confirmed=result.confirmed if result else None
            )
        except Case.DoesNotExist:
            if result:
                # The submitted source was withdrawn or rejected. Do not present an old match.
                return _unavailable(request, pk)
            if problem:
                # A case closed after validation can disappear before the form is redrawn.
                refusal = redirect_if_closed(request, pk, records=True)
                if refusal is not None:
                    return refusal
            raise
        roles = menu_reading(request, user)
    shown.append(page.source)
    # Even a result superseded before this redraw remains in the scan history.
    recorded = result is not None
    mismatch_source_out = False
    if result:
        # A new count or a different set of material can commit after verification and
        # before this reading, even while the slide identifiers still look the same.
        # A send-out can also suspend confirmation or an inventory. An observed
        # mismatch stays useful through that pause.
        mismatch = result.outcome == Outcome.MISMATCH
        mismatch_source_out = (
            mismatch and result.confirmed != page.confirmed and page.source in page.out
        )
        if (
            result.outcome == Outcome.STALE
            or (result.outcome == Outcome.MATCHED and result.item in page.out)
            or (result.confirmed != page.confirmed and not mismatch_source_out)
            or page.material != result.material
            or (
                page.assembly
                and (
                    page.assembly.inventory_id != result.inventory_id
                    or (page.assembly.changed and not (mismatch and page.out))
                )
            )
        ):
            result = None
            problem = "Work changed. Check the current list and scan again."
        elif result.outcome == Outcome.UNKNOWN:
            problem = UNKNOWN
        elif result.outcome == Outcome.MISMATCH and result.item.case_id != pk:
            shown.append(result.item)
    bench_label, route = BENCH[page.station]
    inventory_form = None
    if page.assembly and page.assembly.start_token:
        inventory_form = EvidenceForm(initial={"token": page.assembly.start_token}, auto_id=False)
    response = _display(
        request,
        token=page.token,
        problem=problem,
        result=result,
        page=page,
        page_title=f"{page.station.label} · {page.number}",
        bench_label=bench_label,
        bench_url=reverse(route, args=[pk]),
        assembly=page.assembly,
        inventory_form=inventory_form,
        mismatch_source_out=mismatch_source_out,
        **roles,
    )
    response.vr_case_post_saved = recorded
    return response


def _unavailable(request, pk):
    with one_reading():
        if not case_records(reading_account(request)).filter(pk=pk).exists():
            raise Http404
    messages.warning(
        request, "This check is no longer available. Review the case before continuing."
    )
    return redirect("cases:detail", pk=pk)
