"""Read further-work records and submit decisions through the locked services."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from cases.models import Case
from cases.selectors import case_records
from cases.status import status_of
from catalog.models import MARKER_KINDS
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from custody.material import valid_id
from histology.permissions import can_check
from reports.services import can_add_addendum
from reports.stage import SIGNED_OUT
from signout import marker_selectors
from signout.permissions import can_take

from . import evidence, links, selectors, services
from .actions import ACTIONS, field_names
from .forms import OrderForm, PanelOrderForm
from .models import Observation, Order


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


def _crumbs(case_id, case_number, *tail, case_route="signout:case"):
    return [
        ("Cases", reverse("cases:list")),
        (case_number, reverse(case_route, args=[case_id])),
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


def _matches_order_review(user, case_id, previous_token, current_token, *, panel_revision_id=None):
    action = "place" if panel_revision_id is None else "place_panel"
    try:
        previous = evidence.read(user, action, case_id, panel_revision_id, previous_token)
    except ValidationError:
        return False
    current = evidence.read(user, action, case_id, panel_revision_id, current_token)
    return previous.reading == current.reading


def _order_post_reader(request, case_id):
    with one_reading():
        user = reading_account(request)
        _visible_case(user, case_id)
        if not can_take(user):
            raise PermissionDenied
        return user, status_of(user, case_id) == SIGNED_OUT


def _read_order_options(request, case_id):
    with one_reading():
        user = reading_account(request)
        case = _visible_case(user, case_id)
        options = selectors.options(user, case_id)
        if options is None:
            raise PermissionDenied
        selectors.note(request, user, case_id)
        return user, case, options, menu_reading(request, user)


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@sensitive_post_parameters()
@sensitive_variables()
def order(request, case_id):
    form = None
    stale = ""
    if request.method == "POST":
        user, signed = _order_post_reader(request, case_id)
        form = OrderForm(request.POST, signed=signed)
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

    user, case, options, context = _read_order_options(request, case_id)
    title = "Order further work"
    if form is None:
        target = request.GET.get("target")
        form = OrderForm(
            signed=options.signed,
            initial={
                "token": options.token,
                "target_id": next(
                    (row.pk for row in options.targets if str(row.pk) == target), None
                ),
            },
        )
    elif (
        not stale
        and options.signed
        and not _matches_order_review(user, case_id, form["token"].value(), options.token)
    ):
        # A missing report version can also come from a form reviewed before R1.
        stale = evidence.CHANGED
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
            "case_id": case_id,
            "panels": options.panels,
            "form": form,
            "stale": stale,
            "refresh_url": reverse("further_work:order", args=[case_id]),
            "cancel_url": reverse("signout:case", args=[case_id]),
        },
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@sensitive_post_parameters()
@sensitive_variables()
def order_panel(request, case_id, panel_revision_id):
    form = None
    stale = ""
    if request.method == "POST":
        user, signed = _order_post_reader(request, case_id)
        form = PanelOrderForm(request.POST, signed=signed)
        if form.is_valid():
            # An authorized retry can succeed even if the panel is no longer offered.
            try:
                saved = services.place_panel(
                    actor=user,
                    case_id=case_id,
                    panel_revision_id=panel_revision_id,
                    **form.cleaned_data,
                )
            except ValidationError as exc:
                stale = _review_error(form, exc)
            else:
                messages.success(request, "Marker panel ordered.")
                return redirect("further_work:detail", case_id, saved[0].pk)

    user, case, options, context = _read_order_options(request, case_id)
    panel = next((row for row in options.panels if row.pk == panel_revision_id), None)
    if (
        form is not None
        and not stale
        and (
            panel is None
            or not _matches_order_review(
                user,
                case_id,
                form["token"].value(),
                panel.token,
                panel_revision_id=panel_revision_id,
            )
        )
    ):
        stale = evidence.CHANGED
    if stale:
        form = None
    elif panel:
        if form is None:
            form = PanelOrderForm(signed=options.signed, initial={"token": panel.token})
        form.show_options(options)

    title = "Order marker panel"
    order_url = reverse("further_work:order", args=[case_id])
    return render(
        request,
        "further_work/order_panel.html",
        {
            **context,
            "page_title": title,
            "crumbs": _crumbs(
                case_id, options.case_number, ("Order further work", order_url), (title, None)
            ),
            "case_number": options.case_number,
            "is_demonstration": case["is_demonstration"],
            "signed": options.signed,
            "has_sources": bool(options.sources),
            "has_targets": bool(options.targets),
            "panel": panel,
            "form": form,
            "stale": stale,
            "refresh_url": reverse("further_work:order-panel", args=[case_id, panel_revision_id]),
            "order_url": order_url,
        },
    )


def _read_detail(user, case_id, order_id):
    page = selectors.detail(user, case_id, order_id)
    if page is None:
        raise Http404
    return page, _visible_case(user, case_id)


@transaction.non_atomic_requests
@login_required
@require_safe
@sensitive_variables()
def detail(request, case_id, order_id):
    with one_reading():
        user = reading_account(request)
        page, case = _read_detail(user, case_id, order_id)
        selectors.note(request, user, case_id)
        context = menu_reading(request, user)
        can_work_slides = can_check(user)
        may_sign = can_add_addendum(user)
        marker_order = may_sign and page.signed and page.kind in MARKER_KINDS and not page.issued_id
        marker_url = ""
        target_id, target_number = None, ""
        if may_sign and page.completion_id:
            editor = (
                marker_selectors.editor(user, case_id, completion_id=page.completion_id)
                if marker_order
                else None
            )
            if editor:
                marker_url = reverse(
                    "signout:marker-completion", args=[case_id, page.completion_id]
                )
                target_id, target_number = editor.target_id, editor.target_number
            else:
                completion = links.for_addendum(user, case_id, page.completion_id)
                if completion:
                    target_id, target_number = (
                        completion.current_target_id,
                        completion.current_target_number,
                    )
        excluded_markers = (
            marker_selectors.excluded_completions(user, case_id, order_id) if marker_order else ()
        )
    addendum_url = (
        reverse(
            "reports:add_addendum",
            args=[target_number],
            query={"completion": page.completion_id},
        )
        if target_number
        else ""
    )
    action_links = {
        key: reverse(f"further_work:{key}", args=[case_id, order_id]) for key in page.tokens
    }
    case_route = "cases:detail" if page.cancellation_id else "signout:case"
    primary = next(
        (
            key
            for key in ("produce", "end", "scan", "check", "start", "stain")
            if key in action_links
        ),
        None,
    )
    return render(
        request,
        "further_work/detail.html",
        {
            **context,
            "page_title": page.number,
            "crumbs": _crumbs(
                case_id, page.case_number, (page.number, None), case_route=case_route
            ),
            "case_url": reverse(case_route, args=[case_id]),
            "page": page,
            "addendum_url": addendum_url,
            "marker_url": marker_url,
            "excluded_markers": excluded_markers,
            "current_addendum_target": target_number if target_id != page.target_id else "",
            "primary_action": (ACTIONS[primary].title, action_links.pop(primary))
            if primary
            else None,
            "secondary_actions": sorted(
                (
                    (ACTIONS[key].title, url, ACTIONS[key].destructive)
                    for key, url in action_links.items()
                ),
                key=lambda action: not action[2],
            ),
            "can_work_slides": can_work_slides,
            "is_demonstration": case["is_demonstration"],
        },
    )


def _action_reader(request, action):
    user = reading_account(request)
    allowed = can_take(user) if action in ("cancel", "invalidate") else can_check(user)
    if not allowed:
        raise PermissionDenied
    return user


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@sensitive_post_parameters()
@sensitive_variables()
def order_action(request, case_id, order_id, action):
    spec = ACTIONS[action]
    form = None
    stale = ""
    if request.method == "POST":
        with one_reading():
            user = _action_reader(request, action)
            _visible_case(user, case_id)
            if (
                not valid_id(order_id)
                or not Order.objects.filter(pk=order_id, case_id=case_id).exists()
            ):
                raise Http404
        form = spec.form_class(request.POST)
        if form.is_valid():
            try:
                saved = spec.save(
                    actor=user, case_id=case_id, order_id=order_id, **form.cleaned_data
                )
            except ValidationError as exc:
                stale = _review_error(form, exc)
            else:
                if action == "scan" and saved.observation != Observation.MATCHED:
                    messages.warning(request, saved.get_observation_display())
                else:
                    messages.success(request, spec.success)
                return redirect("further_work:detail", case_id, order_id)
        elif form.has_error("token"):
            stale = evidence.CHANGED

        if action == "scan":
            # Keep the error but never send the submitted identifier back.
            safe = request.POST.copy()
            safe["identifier"] = ""
            form.data = safe

    with one_reading():
        user = _action_reader(request, action)
        page, case = _read_detail(user, case_id, order_id)
        selectors.note(request, user, case_id)
        context = menu_reading(request, user)
        current_token = page.tokens.get(action)
    if not current_token:
        stale = page.blocked or evidence.CHANGED

    detail_url = reverse("further_work:detail", args=[case_id, order_id])
    if not stale:
        if form is None:
            form = spec.form_class(initial={"token": current_token})
        fields = [form[name] for name in field_names(action, page)]
        for field in fields:
            if field.name in {"fluorescent", "reaction", "positive", "negative"}:
                field.field.required = True
    else:
        fields = []

    return render(
        request,
        "further_work/action.html",
        {
            **context,
            "page_title": spec.title,
            "crumbs": _crumbs(
                case_id,
                page.case_number,
                (page.number, detail_url),
                (spec.title, None),
                case_route="cases:detail" if page.cancellation_id else "signout:case",
            ),
            "page": page,
            "form": form,
            "fields": fields,
            "no_required_note": not fields,
            "action": action,
            "destructive": spec.destructive,
            "stale": stale,
            "cancel_url": detail_url,
            "is_demonstration": case["is_demonstration"],
        },
    )
