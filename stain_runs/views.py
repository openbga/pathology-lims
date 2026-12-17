"""Staff pages for reviewing a roster, verifying its slides and recording a run result."""

import json
from dataclasses import replace

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.http import require_http_methods, require_safe

from cases.models import Case
from cases.selectors import case_records
from catalog.selectors import ahead_of_default
from core import access
from core.concurrency import one_reading, reading_account
from core.ids import whole_number
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from core.patient_information import handles_patient_information
from custody.material import valid_id
from histology.forms import AHEAD
from referrals.guards import OUT
from stations.models import Outcome as ScanOutcome
from stations.views import CAMERA_POLICY, UNKNOWN

from . import evidence, selectors, services
from .forms import (
    AbandonForm,
    EndForm,
    EndReviewProof,
    RepeatFilter,
    RunFilter,
    RunScanForm,
    StartConfirmationForm,
    StartReviewForm,
)
from .models import Outcome, Reaction, Run
from .permissions import require_stainer

RUN_COLUMNS = {
    "run": "pk",
    "stainer": "stainer",
    "stain": "stain_code",
    "started": ("started_at", "pk"),
    "expected": "expected",
    "counted": "counted",
    "unscanned": "missing",
}
REPEAT_COLUMNS = {
    "slide": "identifier",
    "stainer": "stainer",
    "stain": "stain_code",
    "ended": "ended_at",
}
OUTCOME_TONES = {
    "": "info",
    Outcome.ACCEPTABLE: "success",
    Outcome.UNACCEPTABLE: "danger",
    Outcome.MISSING: "warning",
    Outcome.NOT_REQUIRED: "neutral",
    Outcome.ABANDONED: "neutral",
}


def _run_status(outcome):
    return {
        "label": Outcome(outcome).label if outcome else "Open",
        "tone": OUTCOME_TONES[outcome],
    }


def _list_status(queryset, filters):
    state = filters.get("state")
    return queryset.filter(ended_at__isnull=state == "open") if state else queryset


def _run_rows(rows):
    return [{**row, "status": _run_status(row["outcome"])} for row in rows]


def _repeat_rows(user, rows):
    run_ids = selectors.readable_run_ids(user, {row["run_id"] for row in rows})
    return [
        {
            **row,
            "run_readable": row["run_id"] in run_ids,
            "status": _run_status(row["outcome"]),
            "reactions": _reaction_labels(row),
            "proposal_url": ""
            if row["out"]
            else reverse("stain_runs:start", query={"slide": row["pk"]}),
        }
        for row in rows
    ]


def _with_run_links(user, page):
    """A slide's history can include runs with other cases outside the reader's scope."""
    current = getattr(page, "pk", None)
    previous = {
        visit.run_id
        for row in page.rows
        for visit in row.control.history
        if visit.run_id != current
    }
    if not previous:
        return page
    readable = frozenset(selectors.readable_run_ids(user, previous))
    rows = tuple(
        replace(row, control=replace(row.control, readable_run_ids=readable)) for row in page.rows
    )
    return replace(page, rows=rows)


def _reaction_labels(values):
    return {
        name: Reaction(values[name]).label
        for name in ("reaction", "positive", "negative")
        if values.get(name)
    }


def _note(request, items):
    # A mismatch already on the roster uses the patient from that roster's reading.
    patients = {}
    for item in items:
        patients.setdefault(item.case_id, item.patient_id)
    for case_id, patient_id in sorted(patients.items()):
        access.note(request, AccessKind.RECORD, target=Case(pk=case_id), patient_id=patient_id)


def _read_run(user, pk):
    try:
        return selectors.workspace(user, run_id=pk)
    except Run.DoesNotExist:
        raise Http404 from None


def _add_errors(form, exc):
    if hasattr(exc, "error_dict"):
        for name, errors in exc.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)


@transaction.non_atomic_requests
@login_required
@require_safe
def run_list(request):
    with one_reading():
        user = reading_account(request)
        return list_response(
            request,
            queryset=selectors.runs(user),
            columns=RUN_COLUMNS,
            default_sort="-started",
            form_class=RunFilter,
            inline=("state",),
            search_fields=("stainer", "stain_code", "operator"),
            refine=_list_status,
            title="Stain runs",
            template="stain_runs/run_list.html",
            placeholder="Stainer, stain code or operator",
            present=_run_rows,
            extra=menu_reading(request, user),
        )


@transaction.non_atomic_requests
@login_required
@require_safe
def repeat(request):
    with one_reading():
        user = reading_account(request)
        return list_response(
            request,
            queryset=selectors.to_repeat(user),
            columns=REPEAT_COLUMNS,
            default_sort="ended",
            form_class=RepeatFilter,
            inline=("ahead",),
            search_fields=("identifier", "stain_code", "stainer"),
            refine=_repeat_priority,
            title="Control not acceptable",
            template="stain_runs/repeat.html",
            placeholder="Slide, stain code or stainer",
            present=lambda rows: _repeat_rows(user, rows),
            extra=menu_reading(request, user),
        )


def _repeat_priority(queryset, filters):
    if filters.get("ahead") == AHEAD:
        return queryset.filter(ahead_of_default("part__case__priority"))
    return queryset


def _reopen_selection(user, submitted):
    previous = submitted.reviewed_selection()
    evidence.read(user, previous["token"], "start")
    keys = previous["slide_ids"]
    rows = selectors.reviewed_rows(user, keys)
    eligible = set(selectors.available(user).filter(pk__in=keys).values_list("pk", flat=True))
    return (
        {
            "stainer": previous["stainer"],
            "slide_ids": [row.item.pk for row in rows if row.item.pk in eligible],
        },
        tuple(row for row in rows if row.item.pk not in eligible),
        len(rows) != len(keys),
        rows,
    )


def _entry_form(user, data, initial=None):
    form = StartReviewForm(user, data, initial=initial)
    if data is not None:
        selection = form.selection()
        if selection:
            try:
                return form, selectors.review(user, **selection)
            except ValidationError as exc:
                _add_errors(form, exc)
    return form, None


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def start(request):
    require_stainer(request.user)
    data = request.POST if request.method == "POST" else None
    submitted = StartConfirmationForm(data) if data is not None and "token" in data else None
    edit = submitted is not None and data.getlist("action") == ["edit"]
    problem = None
    if submitted is not None and not edit:
        try:
            pk = services.start(actor=request.user, **submitted.submission())
        except ValidationError as exc:
            problem = exc
        except Case.DoesNotExist:
            problem = ValidationError(evidence.CHANGED)
        else:
            return redirect("stain_runs:workspace", pk=pk)

    with one_reading():
        user = reading_account(request)
        require_stainer(user)
        initial = None
        reopened = None
        review = None
        unavailable = ()
        inaccessible = False
        if submitted is not None:
            try:
                initial, unavailable, inaccessible, reopened = _reopen_selection(user, submitted)
            except ValidationError:
                problem = ValidationError(evidence.INVALID)
            if (
                initial
                and not unavailable
                and not inaccessible
                and not edit
                and "fluorescent" in getattr(problem, "error_dict", {})
            ):
                try:
                    review = selectors.review(user, **initial)
                except ValidationError as exc:
                    problem = exc
        elif data is None and "slide" in request.GET:
            key = whole_number(request.GET.get("slide"))
            if valid_id(key):
                candidate = selectors.available(user).filter(pk=key).exists()
                rows = selectors.reviewed_rows(user, [key])
                if candidate and rows:
                    initial = {"slide_ids": [key]}
                    reopened = rows
                elif rows and rows[0].status == OUT:
                    unavailable = rows
            if not initial and not unavailable:
                problem = ValidationError(
                    "The proposed slide is no longer available. Choose slides to review."
                )
        if review is None:
            form, review = _entry_form(user, data if submitted is None else None, initial)
        has_choices = bool(review) or form.fields["slide_ids"].queryset.exists()
        if submitted is None and form.has_error("slide_ids", code="invalid_choice"):
            keys = [whole_number(value) for value in data.getlist("slide_ids")]
            unavailable = tuple(
                row
                for row in selectors.reviewed_rows(user, [key for key in keys if valid_id(key)])
                if row.status == OUT
            )
        if review is not None:
            values = {
                "stainer": review.stainer,
                "slide_ids": [row.item.pk for row in review.rows],
                "token": review.token,
            }
            if problem:
                bound = data.copy()
                bound["stainer"] = values["stainer"]
                bound.setlist("slide_ids", values["slide_ids"])
                bound["token"] = values["token"]
                bound.pop("fluorescent", None)
                form = StartConfirmationForm(bound, asks_fluorescent=review.asks_fluorescent)
                form.full_clean()
                if review.asks_fluorescent:
                    problem = None
            else:
                form = StartConfirmationForm(
                    initial=values, asks_fluorescent=review.asks_fluorescent
                )
            displayed = review.rows
        else:
            displayed = reopened or ()
            if reopened is None and has_choices and form.is_bound:
                keys = [option.data["value"] for option in form["slide_ids"].subwidgets]
                displayed = selectors.reviewed_rows(user, keys)
        _note(request, [row.item for row in (*displayed, *unavailable)])
        return render(
            request,
            "stain_runs/start.html",
            {
                "page_title": "New stain run",
                "form": form,
                "review": _with_run_links(user, review) if review else None,
                "unavailable": unavailable,
                "inaccessible": inaccessible,
                "has_choices": has_choices,
                "problem": " ".join(problem.messages) if problem else "",
                **menu_reading(request, user),
            },
        )


def _selected_row(page, chosen):
    return next((row for row in page.rows if row.expected_id == chosen), None)


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def workspace(request, pk):
    require_stainer(request.user)
    result = None
    problem = ""
    chosen = whole_number(request.GET.get("slide"))
    if request.method == "POST":
        try:
            submission = RunScanForm(request.POST).submission()
            chosen = submission["expected_id"]
            result = services.scan(actor=request.user, run_id=pk, **submission)
        except Run.DoesNotExist:
            raise Http404 from None
        except Case.DoesNotExist:
            problem = evidence.CHANGED
        except ValidationError as exc:
            problem = " ".join(exc.messages)

    with one_reading():
        user = reading_account(request)
        page = _read_run(user, pk)
        items = [row.item for row in page.rows]
        if result and result.outcome == ScanOutcome.MISMATCH:
            if case_records(user).filter(pk=result.item.case_id).exists():
                items.append(result.item)
            else:
                problem = "The scanned record is no longer available."
                result = None
        _note(request, items)
        used_row = _selected_row(page, chosen)
        if (result and result.outcome == ScanOutcome.MATCHED) or not used_row or not used_row.token:
            chosen = page.next_id
        selected = _selected_row(page, chosen)
        form = None
        if selected:
            form = RunScanForm(initial={"token": selected.token, "expected_id": chosen})
            form.show_locations(page.locations)
            if problem or result:
                attrs = form.fields["identifier"].widget.attrs
                attrs["aria-describedby"] = "scan-result id_identifier_helptext"
                if problem or result.outcome != ScanOutcome.MATCHED:
                    attrs["aria-invalid"] = "true"
        response = render(
            request,
            "stain_runs/workspace.html",
            {
                "page_title": f"Stain run {pk}",
                "page": _with_run_links(user, page),
                "status": _run_status(page.outcome),
                "selected": selected,
                "scanning": any(row.token for row in page.rows),
                "form": form,
                "result": result,
                "result_row": used_row,
                "problem": problem,
                "unknown": UNKNOWN,
                **menu_reading(request, user),
            },
        )
    if form:
        response["Permissions-Policy"] = CAMERA_POLICY
    return response


def _terminal_signature(user, pk, values):
    """Bind the exact entry reviewed in the browser to the domain's signed roster."""
    return salted_hmac(
        "stain_runs.end_review",
        json.dumps([user.pk, pk, values], sort_keys=True),
        algorithm="sha256",
    ).hexdigest()


def _terminal_form(page, abandon, data=None):
    if abandon:
        return AbandonForm(data, initial={"token": page.abandon_token})
    return EndForm(page, data, initial={"token": page.end_token})


def _same_roster(user, operation, pk, old, new):
    if not new:
        return False
    return (
        evidence.read(user, old, operation, pk).material
        == evidence.read(user, new, operation, pk).material
    )


def _show_terminal(
    request, user, page, form, *, abandon, problem="", confirmation=None, reenter=False
):
    if page.ended_at:
        if problem:
            messages.warning(request, problem)
        return redirect("stain_runs:workspace", pk=page.pk)
    _note(request, [row.item for row in page.rows])
    return render(
        request,
        "stain_runs/terminal.html",
        {
            "page_title": "Abandon stain run" if abandon else "End stain run",
            "page": _with_run_links(user, page),
            "form": form,
            "abandon": abandon,
            "reenter": reenter,
            "problem": problem,
            "confirmation": EndReviewProof(initial={"review": confirmation})
            if confirmation
            else None,
            "reference": form.cleaned_data.get("control_reference") if confirmation else "",
            "reactions": _reaction_labels(form.cleaned_data) if confirmation else {},
            **menu_reading(request, user),
        },
    )


def _terminal(request, pk, *, abandon):
    require_stainer(request.user)
    operation = "abandon" if abandon else "end"
    service = services.abandon if abandon else services.end
    data = request.POST if request.method == "POST" else None
    with one_reading():
        user = reading_account(request)
        page = _read_run(user, pk)
        form = _terminal_form(page, abandon, data)
        if data is None:
            return _show_terminal(request, user, page, form, abandon=abandon)
    problem = ""
    confirmation = None
    action = data.getlist("action")
    try:
        token = form.evidence()
        if not form.is_valid():
            if not _same_roster(user, operation, pk, token, form.initial["token"]):
                raise ValidationError(evidence.CHANGED)
        elif abandon:
            service(actor=request.user, run_id=pk, **form.cleaned_data)
            return redirect("stain_runs:workspace", pk=pk)
        elif "review" in data and action in ([], ["edit"]):
            signature = data.getlist("review")
            if len(signature) != 1 or not constant_time_compare(
                signature[0], _terminal_signature(user, pk, form.cleaned_data)
            ):
                raise ValidationError(evidence.INVALID)
            if not action:
                service(actor=request.user, run_id=pk, **form.cleaned_data)
                return redirect("stain_runs:workspace", pk=pk)
            if not _same_roster(user, operation, pk, token, form.initial["token"]):
                raise ValidationError(evidence.CHANGED)
        elif not action:
            if not _same_roster(user, operation, pk, token, form.initial["token"]):
                raise ValidationError(evidence.CHANGED)
            fields = {name: value for name, value in form.cleaned_data.items() if name != "token"}
            evidence.completion(
                page.stain,
                page.fluorescent,
                **{
                    name: fields.get(name, "")
                    for name in ("control_reference", "reaction", "positive", "negative")
                },
            )
            confirmation = _terminal_signature(user, pk, form.cleaned_data)
            form.hide_entry_fields()
        else:
            raise ValidationError(evidence.INVALID)
    except Run.DoesNotExist:
        raise Http404 from None
    except Case.DoesNotExist:
        problem = evidence.CHANGED
    except ValidationError as exc:
        if hasattr(exc, "error_dict"):
            _add_errors(form, exc)
        else:
            problem = " ".join(exc.messages)

    with one_reading():
        user = reading_account(request)
        current = _read_run(user, pk)
        token = form.cleaned_data.get("token") if hasattr(form, "cleaned_data") else None
        new_token = current.abandon_token if abandon else current.end_token
        try:
            changed = not token or not _same_roster(user, operation, pk, token, new_token)
        except ValidationError:
            changed = True
        if changed:
            problem = problem or evidence.CHANGED
            form = _terminal_form(current, abandon)
            confirmation = None
        return _show_terminal(
            request,
            user,
            current,
            form,
            abandon=abandon,
            problem=problem,
            confirmation=confirmation,
            reenter=changed and bool(new_token),
        )


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def end(request, pk):
    return _terminal(request, pk, abandon=False)


@transaction.non_atomic_requests
@handles_patient_information
@login_required
@require_http_methods(["GET", "POST"])
def abandon(request, pk):
    return _terminal(request, pk, abandon=True)
