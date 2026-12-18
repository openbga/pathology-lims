"""Staff entry of one numbered slide from a gynecologic specimen part."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.http import require_http_methods

from cases.models import Case
from cases.selectors import case_facts, part_rows
from cases.status import CANCELLED, is_closed
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information
from cytology.gynecology import PREPARATION_CHOICES, latest_preparations
from cytology.permissions import require_screener
from requisitions.selectors import part_statuses

from .cytology import NO_METHOD, preparation_options, record_direct
from .forms import NO_STAINS, GynecologicSlideForm, stain_revision_choices
from .models import slide_code

TITLE = "Record slide"
STALE = "The part, slides or stain catalog changed. Reopen the Slides page before recording."
INCOMPLETE = "The form submission was incomplete. Reopen the Slides page before recording."
METHOD_LABELS = dict(PREPARATION_CHOICES)


def _read(request, pk, part_pk):
    reader = reading_account(request)
    require_screener(reader)
    facts = case_facts(reader, pk, records=True)
    if facts is None or not facts.gynecology_workflow:
        raise Http404("No such gynecologic case.")
    part = next((part for part in part_rows(reader, pk, records=True) if part.pk == part_pk), None)
    if part is None:
        raise Http404("No such part in this case.")

    status = part_statuses(reader, pk)[part.pk]
    closed = is_closed(facts.status)
    options = None if closed else preparation_options(reader, pk)[part.pk]
    stains = stain_revision_choices() if options and options.direct_evidence else ()
    if closed:
        _history_id, methods = latest_preparations(pk)
        preparation = methods.get(part.pk)
        blocked = f"This case is closed. Its status is {facts.status_label}."
    else:
        preparation = options.direct_kind
        blocked = options.slide_reason or (NO_STAINS if not stains else "")

    slides_url = reverse("histology:slides", args=[pk])
    cancel_url = reverse("cases:detail", args=[pk]) if facts.status == CANCELLED else slides_url
    context = {
        "page_title": TITLE,
        "crumbs": [
            ("Cases", reverse("cases:list")),
            (facts.number, reverse("cases:detail", args=[pk])),
            ("Slides", slides_url if facts.status != CANCELLED else None),
            (TITLE, None),
        ],
        "case": facts,
        "part": part,
        "holding": status.holding and not closed,
        "preparation": METHOD_LABELS.get(preparation),
        "next_slide": slide_code(part.designator, None, options.first_slide) if not blocked else "",
        "history_url": reverse("cases:detail", args=[pk], fragment="gynecologic-history-heading")
        if blocked == NO_METHOD
        else "",
        "blocked": blocked,
        "cancel_url": cancel_url,
        **menu_reading(request, reader),
    }
    token = (
        salted_hmac(
            "histology.gynecology.slide",
            repr((options.direct_evidence, stains)),
            algorithm="sha256",
        ).hexdigest()
        if not blocked
        else ""
    )
    return context, options, stains, token


def _matches(data, token):
    values = data.getlist("evidence")
    return (
        bool(token)
        and len(values) == 1
        and len(values[0]) == len(token)
        and constant_time_compare(values[0], token)
    )


def _complete(form, data):
    return form.fields.keys() <= data.keys() and all(
        (name in form.fields or name == "csrfmiddlewaretoken") and len(values) == 1
        for name, values in data.lists()
    )


def _errors(form, error):
    if hasattr(error, "error_dict"):
        for name, errors in error.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, error)


def _render(request, context, *, status=200):
    facts = context["case"]
    access.note(request, AccessKind.RECORD, target=Case(pk=facts.pk), patient_id=facts.patient_pk)
    return render(request, "histology/gynecology_slide_form.html", context, status=status)


def _record(request, pk, part_pk):
    with one_reading():
        context, options, stains, token = _read(request, pk, part_pk)
    if request.method != "POST":
        if token:
            context["form"] = GynecologicSlideForm(stains=stains, initial={"evidence": token})
        return _render(request, context)

    form = GynecologicSlideForm(request.POST, stains=stains)
    matches = _matches(request.POST, token)
    complete = _complete(form, request.POST) and not request.FILES
    error = None
    if matches and complete and form.is_valid():
        try:
            slide = record_direct(
                actor=request.user,
                case_id=pk,
                part_id=part_pk,
                evidence=options.direct_evidence,
                kind=options.direct_kind,
                stain_revision_id=form.cleaned_data["stain_revision_id"],
            )
        except ValidationError as exc:
            error = exc
        else:
            code = slide_code(context["part"].designator, None, slide.number)
            messages.success(request, f"Slide {code} recorded.")
            return redirect(context["cancel_url"])

    with one_reading():
        context, _options, _stains, current_token = _read(request, pk, part_pk)
    stale = not matches or current_token != token or getattr(error, "code", None) == "stale"
    if stale or not complete:
        context["blocked"] = context["blocked"] or (STALE if stale else INCOMPLETE)
        return _render(request, context, status=409)
    if error is not None:
        _errors(form, error)
    context["form"] = form
    return _render(request, context)


@transaction.non_atomic_requests
@handles_patient_information
@require_http_methods(["GET", "HEAD", "POST"])
@login_required
def record_slide(request, pk, part_pk):
    try:
        return _record(request, pk, part_pk)
    except (PermissionDenied, Http404) as exc:
        if request.method == "POST" and request.headers.get("X-VR-Form") == "1":
            status = 403 if isinstance(exc, PermissionDenied) else 404
            return HttpResponse(status=status, headers={"HX-Redirect": request.path})
        raise
