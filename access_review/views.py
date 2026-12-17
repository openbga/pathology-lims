"""Activity, the two reports and signed findings. Read and render in one snapshot. Only a
patient report offers a reveal, authorized anew on its own POST."""

from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from accounts import confirmation
from accounts.acting import hold_actor
from accounts.models import User
from accounts.roles import PATIENT_CAPABILITY, has_capability, require_capability
from core import access, reveal_confirmation, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.grids import GridRequest, active_filters, chosen_query, shown
from core.ids import whole_number
from core.lab_profile_views import _service_errors
from core.lists import list_response, presented_page_of, toolbar_context
from core.models import AccessKind, AccessRecord
from core.patient_information import handles_patient_information
from histology.rejections import on_days
from patients.models import Patient

from . import activity, selectors, services
from .forms import ActivityFilter, ActivityPaging, FindingFilter, SignForm
from .models import Finding, WorkspaceVisit
from .permissions import require_reviewer


def _reader(request):
    reader = reading_account(request)
    require_reviewer(reader)
    return reader


def _visit(request, scope, rows):
    access.keep(
        request,
        WorkspaceVisit(
            account_id=access.request_account(request).pk,
            request_ref=getattr(request, "request_id", ""),
            page=request.resolver_match.url_name,
            scope=scope,
            rows=rows,
        ),
    )


def _target(person, patient):
    if patient is not None:
        return "patient", get_object_or_404(
            Patient.objects.only("number", "is_demonstration", "merged_into_id"), pk=patient
        )
    if person is not None:
        user = User.objects.only("username", "is_active").filter(pk=person).first()
        if user is None:
            if not AccessRecord.objects.filter(account_id=person).exists():
                raise Http404
            user = User(pk=person, username=f"Account {person}", is_active=False)
        return "person", user
    return "", None


def _scope(cleaned, grid, report, target):
    values = {}
    for name, value in cleaned.items():
        if value:
            values[name] = value.pk if name in ("patient", "person") else str(value)
    if target is not None:
        values[report] = target.pk
    return {
        **values,
        "report": report or "workspace",
        "sort": grid.sort,
        "per_page": grid.per_page,
        "page": whole_number(grid.page_number) or 1,
    }


def _salt(request, reader):
    # Bind the token to this account and report without putting either in its payload.
    return f"access_review.paging.{reader.pk}.{request.path}"


def _latest(request):
    """Keep the validated filters on this report, starting again on the first page."""
    params = chosen_query(request)
    params.pop("page", None)
    params.pop("snapshot", None)
    return request.path + ("?" + params.urlencode() if params else "")


def _filters(request, reader, report, target, grid):
    params = request.GET.copy()
    tokens = params.pop("snapshot", [])
    form = ActivityFilter(params, types=selectors.record_types(reader), report=report)
    scope = _scope(form.cleaned_data, grid, report, target) if form.is_valid() else None
    # Validate filters separately. An expired list cannot show any rows, but its
    # valid filters can still start a new list. Never discard invalid filters silently.
    latest = _latest(request) if scope is not None else None
    if not tokens:
        return form, scope, None, latest
    try:
        if len(tokens) != 1 or len(tokens[0]) > 512:
            raise signing.BadSignature
        upper = signing.loads(tokens[0], salt=_salt(request, reader), max_age=services.MAX_AGE)
    except signing.BadSignature:
        message = "This list expired or could not be verified. "
        message += (
            "Open Latest activity to start again."
            if latest
            else "Correct the filters and select Apply to start again."
        )
        if request.method == "POST":
            message = f"{services.STALE} {message}"
        form.add_error("source", message)
        return form, None, None, latest
    if scope is not None:
        scope["snapshot"] = upper
    return form, scope, tokens[0], latest


def _paging(request, token):
    """Use the grid's ordinary carry-through for pages, sort, size and filter chips.
    Clear all keeps the same upper bounds."""
    request.GET = request.GET.copy()
    request.GET.pop("snapshot", None)
    clear = request.path
    hidden = []
    if token:
        request.GET["snapshot"] = token
        clear += "?" + urlencode({"snapshot": token})
        hidden = [
            field for field in ActivityPaging(initial=request.GET) if field.name in request.GET
        ]
    return {"clear_url": clear, "paging_fields": hidden}


def _address(request, scope):
    """Carry the selection's actual sort and size, even when saved preferences supplied them."""
    params = request.GET.copy()
    for key in ("page", "per_page", "sort"):
        params[key] = str(scope[key])
    return f"{request.path}?{params.urlencode()}"


def _redraw(request, reader, evidence, refusal):
    """Keep the reviewer's text only in the refused answer. Never draw a password or code."""
    asks_code = confirmation.read(reader).app
    if request.method != "POST":
        return SignForm(initial={"evidence": evidence}, asks_code=asks_code)
    form = SignForm(
        {"findings": request.POST.get("findings", ""), "evidence": evidence}, asks_code=asks_code
    )
    form.is_valid()
    # These fields are deliberately empty on a redraw. Use the errors from the actual attempt.
    for field in (confirmation.PASSWORD_FIELD, confirmation.CODE_FIELD):
        form.errors.pop(field, None)
    if refusal:
        _service_errors(form, refusal)
    return form


def _post(request, person, patient, grid):
    with one_reading():
        reader = _reader(request)
        report, target = _target(person, patient)
        _, scope, _, _ = _filters(request, reader, report, target, grid)
        if scope is None:
            raise ValidationError("Correct the filters before signing.")
        form = SignForm(request.POST, asks_code=confirmation.read(reader).app)
        if not form.is_valid():
            if "evidence" in form.errors:
                raise ValidationError(services.STALE)
            errors = form.errors.as_data()
            errors.pop("findings", None)  # validated again on the redraw
            raise ValidationError(errors)
    cleaned = form.cleaned_data
    return services.sign_findings(
        actor=reader,
        scope=scope,
        evidence=cleaned["evidence"],
        findings=cleaned["findings"],
        password=cleaned[confirmation.PASSWORD_FIELD],
        code=cleaned.get(confirmation.CODE_FIELD),
    )


@transaction.non_atomic_requests
@handles_patient_information
@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def workspace(request, *, person=None, patient=None):
    try:
        grid = GridRequest.parse(request.GET, {"time": "time"}, "-time")
    except ValueError:
        require_reviewer(request.user)
        return HttpResponseBadRequest(
            "Invalid list link. Reopen Access review and choose 25, 50 or 100 rows per page.",
            content_type="text/plain",
        )
    refusal = None
    if request.method == "POST":
        try:
            saved = _post(request, person, patient, grid)
        except ValidationError as error:
            refusal = error
        else:
            messages.success(request, f"Findings {saved.number} signed.")
            return redirect("access_review:finding", pk=saved.pk)
    with one_reading():
        reader = _reader(request)
        report, target = _target(person, patient)
        filters, scope, token, latest = _filters(request, reader, report, target, grid)
        title = "Access review"
        if report == "patient":
            title = f"Patient activity · {target.number}"
        elif report == "person":
            title = f"Person activity · {target.username}"
        page = []
        evidence = None
        facts = {}
        if scope:
            shown(request, grid)
            total, upper = activity.count_and_snapshot(reader, scope)
            if not token:
                token = signing.dumps(upper, salt=_salt(request, reader))
                scope["snapshot"] = upper
            last = max(1, (total + grid.per_page - 1) // grid.per_page)
            scope["page"] = min(last, scope["page"])
            facts, evidence = services.review_page(reader, scope)
            page = presented_page_of(
                facts["rows"], number=scope["page"], count=total, per_page=grid.per_page
            )
        paging = _paging(request, token)
        chips = active_filters(request, filters)
        inline = [key for key in ("source", "person", "kind") if key in filters.fields]
        more = [key for key in filters.fields if key not in inline]
        address = _address(request, scope) if scope else request.path
        context = {
            "page_title": title,
            "report": report,
            "target": target,
            "related": selectors.related_reports(reader, target) if report == "patient" else (),
            "can_reveal": report == "patient" and has_capability(reader, PATIENT_CAPABILITY),
            "workspace_url": reverse("access_review:workspace"),
            "latest_url": latest,
            "address": address,
            "page_obj": page,
            "filter_form": filters,
            "active_filters": chips,
            "sort": grid.sort,
            "per_page": grid.per_page,
            "facts": facts,
            "form": _redraw(request, reader, evidence, refusal) if evidence else None,
            "unsaved": request.POST.get("findings", "") if not evidence else "",
            **paging,
            **toolbar_context(filters, chips, inline=inline, more=more),
        }
        response = render(request, "access_review/activity.html", context)
        _visit(request, scope or {"invalid": True}, len(page))
        if target:
            history = scope and scope.get("source") == "change"
            access.note(
                request, AccessKind.HISTORY if history else AccessKind.ACCESS, target=target
            )
    return response


@handles_patient_information
@never_cache
@login_required
@require_POST
def reveal(request, pk):
    with transaction.atomic():
        current = hold_actor(request.user)
        require_reviewer(current)
        require_capability(current, PATIENT_CAPABILITY)
        if not reveal_confirmation.may_reveal(request):
            return reveal_confirmation_views.ask(request)
        patient = get_object_or_404(
            Patient.objects.values(
                "pk", "number", "is_demonstration", "given_names", "family_name"
            ),
            pk=pk,
        )
        name = " ".join(
            part for part in (patient.pop("given_names"), patient.pop("family_name")) if part
        )
        access.note(request, AccessKind.REVEALED, target=Patient(pk=pk))
        label = "Name"
        back = reverse("access_review:patient", args=[pk])
        return render(
            request,
            "patients/_revealed.html"
            if request.headers.get("HX-Request")
            else "patients/revealed.html",
            {
                "patient": patient,
                "page_title": label,
                "label": label,
                "lines": [name] if name else [],
                "back": back,
                "forget_text": "Hidden after leaving the page. Reveal the name again.",
                "crumbs": [("Access review", None), (patient["number"], back), (label, None)],
            },
        )


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_safe
def findings(request):
    with one_reading():
        _reader(request)

        def page_of(cleaned, grid):
            rows = Finding.objects.select_related("signature").only(
                "rows", "signature__signer_username", "signature__signed_at"
            )
            if cleaned is None:
                rows = rows.none()
                scope = {"invalid": True}
            else:
                rows = rows.filter(
                    on_days("signature__signed_at", cleaned["date_from"], cleaned["date_to"])
                )
                if reviewer := cleaned["person"]:
                    rows = rows.filter(signature__signed_by_id=reviewer.pk)
                scope = _scope(cleaned, grid, "findings", None)
            page = grid.page(rows, {"time": "signature__signed_at", "number": "pk"})
            if cleaned is not None:
                scope["page"] = page.number
            _visit(request, scope, len(page))
            return page

        return list_response(
            request,
            page_of=page_of,
            title="Signed findings",
            template="access_review/findings.html",
            form_class=FindingFilter,
            columns={"time": "signature__signed_at", "number": "pk"},
            default_sort="-time",
            inline=("person", "date_from", "date_to"),
        )


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_safe
def finding(request, pk):
    with one_reading():
        reader = _reader(request)
        saved = get_object_or_404(Finding.objects.select_related("signature"), pk=pk)
        facts = selectors.signed_facts(reader, saved)
        response = render(
            request,
            "access_review/finding.html",
            {
                "page_title": saved.number,
                "signature": saved.signature if facts else None,
                "facts": facts,
                "list_url": reverse("access_review:findings"),
            },
        )
        access.note(request, AccessKind.RECORD, target=saved)
        return response
