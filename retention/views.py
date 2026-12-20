"""The Retention rules page (Setup), its forms, and the hold and release forms of a case.

Every staff role reads the rules; the keepers (retention.permissions) change them and place and
release holds, checked again in retention.services on the account as it holds it."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from accounts.roles import require_staff
from cases.models import Case
from cases.selectors import case_records
from catalog.views import _contention, _errors
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind, AuditEvent
from core.signoffs import name_of

from . import services
from .forms import HoldForm, ReleaseForm, RuleEditForm, RuleForm
from .models import ItemType, PeriodUnit, RetentionHold, RetentionRule, StartEvent
from .permissions import KEEPER_ROLES, require_keeper

TITLE = "Retention rules"
SECTION = "Setup"
RULE_TYPE = RetentionRule._meta.label_lower


def _label(choices, value):
    return choices(value).label if value in choices.values else (value or "")


def _rule_changes(before, after):
    rows = (
        ("Period", "amount", str),
        ("Unit", "unit", lambda value: _label(PeriodUnit, value)),
        ("Counted from", "starts_from", lambda value: _label(StartEvent, value)),
        ("Source", "source", str),
        ("Active", "is_active", lambda value: "Yes" if value else "No"),
    )
    return [
        (label, shown(before.get(name)), shown(after.get(name)))
        for label, name, shown in rows
        if name in after and before.get(name) != after.get(name)
    ]


def _history(rules):
    names = {rule.pk: rule.get_item_type_display() for rule in rules}
    entries = []
    events = (
        AuditEvent.objects.filter(object_type=RULE_TYPE)
        .select_related("actor")
        .order_by("occurred_at", "id")
    )
    for event in events:
        before, after = event.before or {}, event.after or {}
        created = event.action.endswith(".created")
        name = names.get(int(event.object_id), "A rule")
        detail = None
        if created:
            detail = RetentionRule(
                amount=after.get("amount") or 0,
                unit=after.get("unit") or "",
                starts_from=after.get("starts_from") or "",
            ).period
        entries.append(
            {
                "title": f"Rule {'added' if created else 'changed'}: {name}",
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "changes": [] if created else _rule_changes(before, after),
                "detail": detail,
            }
        )
    return entries


def _demonstration():
    from core import demo
    from core.models import Lab

    lab = Lab.objects.first()
    return lab is not None and demo.is_sealed(lab)


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
@require_http_methods(["GET"])
def rules(request):
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        roles = menu_reading(request, reader)
        found = list(RetentionRule.objects.order_by("-is_active", "item_type", "pk"))
        order = {value: index for index, value in enumerate(ItemType.values)}
        found.sort(key=lambda rule: (not rule.is_active, order.get(rule.item_type, 99), rule.pk))
        active = [rule for rule in found if rule.is_active]
        context = {
            "page_title": TITLE,
            "section": SECTION,
            "rules": found,
            "active_rules": len(active),
            "uncovered": [
                label
                for value, label in ItemType.choices
                if not any(rule.item_type == value for rule in active)
            ],
            "can_keep": bool(roles["user_roles"].intersection(KEEPER_ROLES)),
            "history": _history(found),
            "demonstration": _demonstration(),
            **roles,
        }
    return render(request, "retention/rules.html", context)


def _crumbs(title):
    return [(SECTION, None), (TITLE, reverse("retention:rules")), (title, None)]


@login_required
@require_http_methods(["GET", "POST"])
def rule_create(request):
    require_keeper(request.user)
    form = RuleForm(request.POST if request.method == "POST" else None)
    back = reverse("retention:rules")
    if request.method == "POST" and form.is_valid():
        try:
            rule = services.create_rule(actor=request.user, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, f"Rule added for {rule.get_item_type_display().lower()}.")
            return redirect(back)
    title = "New retention rule"
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": title,
            "submit_label": "Create rule",
            "form": form,
            "keep": "retention-rule-new",
            "crumbs": _crumbs(title),
            "cancel_url": back,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def rule_edit(request, pk):
    require_keeper(request.user)
    rule = get_object_or_404(RetentionRule, pk=pk)
    form = RuleEditForm(
        request.POST if request.method == "POST" else None,
        initial={
            "expected_revision": rule.revision,
            "amount": rule.amount,
            "unit": rule.unit,
            "starts_from": rule.starts_from,
            "source": rule.source,
            "is_active": rule.is_active,
        },
    )
    back = reverse("retention:rules")
    if request.method == "POST" and form.is_valid():
        try:
            services.update_rule(actor=request.user, rule_id=rule.pk, **form.cleaned_data)
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(request, "Changes recorded with their reason.")
            return redirect(back)
    elif form.is_bound:
        posted = form.data.get("expected_revision")
        if posted not in (None, "", str(rule.revision)):
            form.add_error(None, services.RULE_CHANGED)
    name = rule.get_item_type_display().lower()
    title = f"Edit the rule for {name}"
    return render(
        request,
        "core/record_form.html",
        {
            "page_title": title,
            "submit_label": "Save changes",
            "form": form,
            "object": rule,
            "inactive_notice": "This rule is retired and gives no retain-until dates.",
            "crumbs": _crumbs(f"Rule for {name}"),
            "cancel_url": back,
        },
    )


def _case(reader, case_id):
    case = (
        case_records(reader)
        .filter(pk=case_id)
        .values_list("pk", "number", "is_demonstration", "patient_id", named=True)
    )
    found = case.first()
    if found is None:
        raise Http404
    return found


def _hold_page(request, case_id, *, release):
    require_keeper(request.user)
    form_type = ReleaseForm if release else HoldForm
    form = form_type(request.POST if request.method == "POST" else None)
    back = reverse("cases:detail", args=[case_id])
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            if release:
                services.release_hold(
                    actor=request.user, case_id=case_id, hold_id=data["hold"], reason=data["reason"]
                )
            else:
                services.place_hold(actor=request.user, case_id=case_id, reason=data["reason"])
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(
                request, "Retention hold released." if release else "Retention hold placed."
            )
            return redirect(back)
    with one_reading():
        reader = reading_account(request)
        require_keeper(reader)
        case = _case(reader, case_id)
        roles = menu_reading(request, reader)
        hold = (
            RetentionHold.objects.filter(case_id=case.pk, released_at__isnull=True)
            .select_related("placed_by")
            .first()
        )
    blocked = ""
    if form.is_bound and form.errors:
        pass  # A refused save is drawn again with its reason and what was typed.
    elif release and hold is None:
        blocked = "This case has no retention hold to release."
    elif not release and hold is not None:
        blocked = "This case is already on a retention hold."
    elif release and not form.is_bound:
        form = ReleaseForm(initial={"hold": hold.pk})
    access.note(request, AccessKind.RECORD, target=Case(pk=case.pk), patient_id=case.patient_id)
    title = "Release retention hold" if release else "Place retention hold"
    return render(
        request,
        "retention/hold_form.html",
        {
            **roles,
            "page_title": title,
            "submit_label": title,
            "case": case,
            "hold": hold,
            "placed_by": name_of(hold.placed_by) if hold else "",
            "release": release,
            "form": None if blocked else form,
            "blocked": blocked,
            "cancel_url": back,
            "crumbs": [("Cases", reverse("cases:list")), (case.number, back), (title, None)],
        },
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def hold_place(request, case_id):
    return _hold_page(request, case_id, release=False)


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def hold_release(request, case_id):
    return _hold_page(request, case_id, release=True)
