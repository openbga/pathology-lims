"""Read further-work records and submit decisions through the locked services."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from cases.models import Case
from cases.selectors import case_records
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from custody.material import valid_id
from reports.services import can_add_addendum
from signout.permissions import can_take

from . import evidence, links, selectors, services
from .forms import OrderForm


def _visible_case(user, case_id):
    if not valid_id(case_id):
        raise Http404
    found = (
        Case.objects.filter(pk=case_id, pk__in=case_records(user))
        .values("is_demonstration")
        .first()
    )
    if found is None:
        raise Http404
    return found


def _crumbs(case_id, case_number, *tail):
    return [
        ("Cases", reverse("cases:list")),
        (case_number, reverse("signout:case", args=[case_id])),
        *tail,
    ]


def _review_error(form, exc):
    if getattr(exc, "code", None) == "changed" or form.has_error("token"):
        return evidence.CHANGED
    if hasattr(exc, "message_dict"):
        for name, errors in exc.message_dict.items():
            form.add_error(name if name in form.fields else None, errors)
    else:
        form.add_error(None, exc)
    return ""


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@sensitive_post_parameters()
def order(request, case_id):
    form = None
    stale = ""
    if request.method == "POST":
        with one_reading():
            user = reading_account(request)
            _visible_case(user, case_id)
            if not can_take(user):
                raise PermissionDenied
        form = OrderForm(request.POST)
        if form.is_valid():
            try:
                saved = services.place(actor=user, case_id=case_id, **form.cleaned_data)
            except ValidationError as exc:
                stale = _review_error(form, exc)
            else:
                messages.success(request, "Further work ordered.")
                return redirect("further_work:detail", case_id, saved.pk)
        elif form.has_error("token"):
            stale = evidence.CHANGED

    with one_reading():
        user = reading_account(request)
        case = _visible_case(user, case_id)
        options = selectors.options(user, case_id)
        if options is None:
            raise PermissionDenied
        selectors.note(request, user, case_id)
        context = menu_reading(request, user)

    title = "Order further work"
    if form is None:
        target = request.GET.get("target")
        form = OrderForm(
            initial={
                "token": options.token,
                "target_id": next(
                    (row.pk for row in options.targets if str(row.pk) == target), None
                ),
            }
        )
    form.show_options(options)
    return render(
        request,
        "further_work/order.html",
        {
            **context,
            "page_title": title,
            "crumbs": _crumbs(case_id, options.case_number, (title, None)),
            "case_number": options.case_number,
            "is_demonstration": case["is_demonstration"],
            "signed": options.signed,
            "has_sources": bool(options.sources),
            "has_targets": bool(options.targets),
            "has_replacements": bool(options.replacements),
            "form": form,
            "stale": stale,
            "refresh_url": reverse("further_work:order", args=[case_id]),
            "cancel_url": reverse("signout:case", args=[case_id]),
        },
    )


def _read_detail(request, case_id, order_id):
    user = reading_account(request)
    page = selectors.detail(user, case_id, order_id)
    if page is None:
        raise Http404
    return user, page, _visible_case(user, case_id)


@transaction.non_atomic_requests
@login_required
@require_safe
def detail(request, case_id, order_id):
    with one_reading():
        user, page, case = _read_detail(request, case_id, order_id)
        selectors.note(request, user, case_id)
        context = menu_reading(request, user)
        completion = (
            links.for_addendum(user, case_id, page.completion_id)
            if page.completion_id and can_add_addendum(user)
            else None
        )
    addendum_url = ""
    if completion:
        target = reverse("reports:add_addendum", args=[completion.current_target_number])
        addendum_url = f"{target}?{urlencode({'completion': completion.pk})}"
    return render(
        request,
        "further_work/detail.html",
        {
            **context,
            "page_title": page.number,
            "crumbs": _crumbs(case_id, page.case_number, (page.number, None)),
            "page": page,
            "addendum_url": addendum_url,
            "is_demonstration": case["is_demonstration"],
        },
    )
