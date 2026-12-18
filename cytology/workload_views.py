"""Staff pages for cytology workload, with fresh reads on form redraw."""

import re
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe

from cases.days import laboratory_date, laboratory_zone
from core.concurrency import one_reading, reading_account
from core.demo import is_sealed
from core.lab_profile import can_manage
from core.lab_profile_views import menu_reading
from core.models import Lab
from core.patient_information import handles_patient_information
from core.signoffs import name_of

from .permissions import require_workload_recorder
from .workload import assess_limit, declare_day, save_policy
from .workload_forms import WorkloadDateForm, WorkloadDayForm, WorkloadLimitForm, WorkloadPolicyForm
from .workload_selectors import (
    assessment_for,
    can_supervise,
    day_for,
    limits_for,
    missing_days,
    policy_for,
)

MY_WORKLOAD = "cytology:workload"
PERSON = "cytology:workload-person"
LIMITS = "cytology:workload-limits"
DECLARATION = "cytology:workload-declaration"
ASSESSMENT = "cytology:workload-assessment"
POLICY = "cytology:workload-policy"


def _demonstration():
    lab = Lab.objects.first()
    return lab is not None and is_sealed(lab)


def _day_url(route, day):
    return reverse(route, query={"day": day.isoformat()})


def _requested_day(request, today):
    dates = request.GET.getlist("day")
    if not dates:
        return today
    if len(dates) == 1 and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", dates[0]):
        try:
            return date.fromisoformat(dates[0])
        except ValueError:
            pass
    raise Http404("Workload date unavailable.")


def _filter(request, key, allowed):
    values = request.GET.getlist(key)
    if not values:
        return None
    if len(values) != 1 or values[0] not in allowed:
        raise Http404("Workload filter unavailable.")
    return values[0]


def _page(request, reader, title, item, *trail):
    return {
        **menu_reading(request, reader),
        "page_title": title,
        "nav_item": item,
        "crumbs": [*trail, (title, None)],
        "laboratory_zone": laboratory_zone(),
    }


def _day_page(request, user_id=None):
    with one_reading():
        reader = reading_account(request)
        own_page = user_id is None
        if own_page:
            require_workload_recorder(reader)
            user_id = reader.pk
        elif not can_supervise(reader):
            raise PermissionDenied
        now = timezone.now()
        today = laboratory_date(now)
        _filter(request, "view", {"rolling", "missing"} if own_page else {"rolling"})
        reading = day_for(reader, user_id, _requested_day(request, today), now)
        if own_page:
            title, item, trail = "My workload", "my-workload", ()
            today_url = reverse(MY_WORKLOAD)
        else:
            title, item = "Screener workload", "workload-limits"
            trail = (("Workload limits", reverse(LIMITS)),)
            today_url = reverse(PERSON, kwargs={"user_id": user_id})
        return render(
            request,
            "cytology/workload_day.html",
            {
                **_page(request, reader, title, item, *trail),
                "reading": reading,
                "own_page": own_page,
                "date_form": WorkloadDateForm(initial={"day": reading.day}),
                "today_url": today_url,
                "declaration_url": _day_url(DECLARATION, reading.day) if own_page else "",
                "missing": missing_days(reader, now) if own_page else (),
                "demonstration": _demonstration(),
            },
        )


@transaction.non_atomic_requests
@handles_patient_information
@require_safe
@login_required
def workload(request):
    return _day_page(request)


@transaction.non_atomic_requests
@handles_patient_information
@require_safe
@login_required
def workload_person(request, user_id):
    return _day_page(request, user_id)


@transaction.non_atomic_requests
@handles_patient_information
@require_safe
@login_required
def workload_limits(request):
    with one_reading():
        reader = reading_account(request)
        if not can_supervise(reader):
            raise PermissionDenied
        due = _filter(request, "due", {"yes"}) == "yes"
        unassessed = _filter(request, "unassessed", {"yes"}) == "yes"
        if due and unassessed:
            raise Http404("Choose one workload limit filter.")
        reading = limits_for(
            reader, laboratory_date(timezone.now()), due=due, unassessed=unassessed
        )
        return render(
            request,
            "cytology/workload_limits.html",
            {
                **_page(request, reader, "Workload limits", "workload-limits"),
                "reading": reading,
                "tabs": (
                    {
                        "label": "All screeners",
                        "url": reverse(LIMITS),
                        "current": not (due or unassessed),
                    },
                    {
                        "label": f"Due for reassessment ({reading.due_count})",
                        "url": reverse(LIMITS, query={"due": "yes"}),
                        "current": due,
                    },
                    {
                        "label": f"Unassessed ({reading.unassessed_count})",
                        "url": reverse(LIMITS, query={"unassessed": "yes"}),
                        "current": unassessed,
                    },
                ),
                "can_manage_policy": can_manage(reader),
                "demonstration": _demonstration(),
            },
        )


def _form_errors(form, error):
    if hasattr(error, "error_dict"):
        for name, errors in error.error_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, error)


def _editor(request, read, save, success):
    try:
        with one_reading():
            reader = reading_account(request)
            context = read(request, reader)
        form = context["form"]
        if request.method == "POST" and form is not None:
            error = None
            if request.FILES:
                error = ValidationError("This form does not accept attachments.")
            elif form.is_valid():
                try:
                    save(reader, context, form.cleaned_data)
                except ValidationError as exc:
                    error = exc
                else:
                    messages.success(request, success)
                    return redirect(context["success_url"])
            with one_reading():
                reader = reading_account(request)
                context = read(request, reader)
            if error and context["form"] is not None:
                _form_errors(context["form"], error)
        status = 409 if request.method == "POST" and context["form"] is None else 200
        return render(request, "cytology/workload_editor.html", context, status=status)
    except (PermissionDenied, Http404) as error:
        if request.headers.get("X-VR-Form") == "1":
            status = 403 if isinstance(error, PermissionDenied) else 404
            return HttpResponse(status=status, headers={"HX-Redirect": request.get_full_path()})
        raise


def _post(request):
    return request.POST if request.method == "POST" else None


def _declaration(request, reader):
    require_workload_recorder(reader)
    now = timezone.now()
    day = _requested_day(request, laboratory_date(now))
    reading = day_for(reader, reader.pk, day, now)
    head = next(iter(reading.declarations), None)
    title = "Correct hours" if head else "Record hours"
    day_url = _day_url(MY_WORKLOAD, day)
    return {
        **_page(request, reader, title, "my-workload", ("My workload", day_url)),
        "form": WorkloadDayForm(_post(request), head=head, day_hours=reading.day_hours),
        "history": reading.declarations,
        "date": day,
        "person": reading.user_name,
        "recorder": name_of(reader),
        "kind": "declaration",
        "action_url": _day_url(DECLARATION, day),
        "cancel_url": day_url,
        "success_url": day_url,
    }


def _save_declaration(reader, context, values):
    declare_day(actor=reader, day=context["date"], **values)


@transaction.non_atomic_requests
@handles_patient_information
@require_http_methods(["GET", "HEAD", "POST"])
@login_required
def workload_declaration(request):
    return _editor(request, _declaration, _save_declaration, "Screening hours saved.")


def _assessment(request, reader, user_id):
    reading = assessment_for(reader, user_id)
    head = next(iter(reading.assessments), None)
    title = "Update assessment" if head else "Record assessment"
    return {
        **_page(request, reader, title, "workload-limits", ("Workload limits", reverse(LIMITS))),
        "form": WorkloadLimitForm(_post(request), head=head) if reading.policy else None,
        "history": reading.assessments,
        "policy": reading.policy,
        "person": reading.user_name,
        "recorder": name_of(reader),
        "kind": "assessment",
        "action_url": reverse(ASSESSMENT, kwargs={"user_id": user_id}),
        "cancel_url": reverse(LIMITS),
        "success_url": reverse(LIMITS),
        "can_manage_policy": can_manage(reader),
        "demonstration": _demonstration(),
    }


@transaction.non_atomic_requests
@handles_patient_information
@require_http_methods(["GET", "HEAD", "POST"])
@login_required
def workload_assessment(request, user_id):
    def save(reader, context, values):
        assess_limit(actor=reader, user_id=user_id, **values)

    return _editor(
        request,
        lambda request, reader: _assessment(request, reader, user_id),
        save,
        "Workload assessment saved.",
    )


def _policy(request, reader):
    history = policy_for(reader)
    head = next(iter(history), None)
    return {
        **_page(request, reader, "Workload policy", "workload-policy"),
        "form": WorkloadPolicyForm(_post(request), head=head),
        "history": history,
        "recorder": name_of(reader),
        "kind": "policy",
        "submit_label": "Save policy",
        "action_url": reverse(POLICY),
        "cancel_url": reverse("lab-profile"),
        "success_url": reverse("lab-profile"),
        "demonstration": _demonstration(),
    }


def _save_policy(reader, context, values):
    save_policy(actor=reader, **values)


@transaction.non_atomic_requests
@handles_patient_information
@require_http_methods(["GET", "HEAD", "POST"])
@login_required
def workload_policy(request):
    return _editor(request, _policy, _save_policy, "Laboratory workload policy saved.")
