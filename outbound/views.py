"""Export targets and outbound messages, for administrators (outbound.permissions, checked again by
outbound.services). Each page is drawn from one reading. A message shows a report version's number
and how its delivery stands: no page names a patient or shows report content."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from external_systems.views import _save

from . import selectors, services
from .forms import MessageFilter, ResendForm, TargetEditForm, TargetFilter, TargetForm
from .models import Status
from .permissions import require_keeper

MESSAGES, TARGETS = "Outbound messages", "Export targets"
TARGET_COLUMNS = {
    "name": "name",
    "folder": "folder",
    "waiting": "waiting",
    "failed": "failed",
    "is_active": "is_active",
}
MESSAGE_COLUMNS = {
    "report": "version__number",
    "target": "target__name",
    "queued": "queued_at",
    "attempts": "attempts",
}


def _refine(rows, cleaned):
    if status := cleaned.get("status"):
        rows = rows.filter(selectors.STATUSES[status][1])
    return rows


# Shared with the dashboard figure (outbound.dashboard), so the two count the same rows.
MESSAGE_FILTERS = {
    "form_class": MessageFilter,
    "search_fields": ("version__number",),
    "filter_fields": {"target": "target"},
    "refine": _refine,
}


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
@require_GET
def target_list(request):
    with one_reading():
        reader = reading_account(request)
        return list_response(
            request,
            queryset=selectors.targets(reader),
            columns=TARGET_COLUMNS,
            default_sort="name",
            form_class=TargetFilter,
            search_fields=("name", "folder"),
            present=selectors.with_folders,
            template="outbound/targets.html",
            title=TARGETS,
            placeholder="Name or folder",
            inline=("active",),
            extra=menu_reading(request, reader),
        )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def target_form(request, pk=None):
    require_keeper(request.user)
    form_class = TargetForm if pk is None else TargetEditForm
    form = form_class(request.POST) if request.method == "POST" else None

    def save(data):
        if pk is None:
            services.create_target(actor=request.user, **data)
        else:
            services.update_target(actor=request.user, target_id=pk, **data)

    if form is not None and form.is_valid() and _save(form, save):
        messages.success(
            request, f"{form.cleaned_data['name']} added." if pk is None else "Changes recorded."
        )
        return redirect("outbound:targets")
    with one_reading():
        reader = reading_account(request)
        target = None
        if pk is not None:
            target = selectors.targets(reader).filter(pk=pk).first()
            if target is None:
                raise Http404("No such export target.")
        roles = menu_reading(request, reader)
    if form is None:
        form = form_class(
            initial={
                "name": target.name,
                "folder": target.folder,
                "is_active": target.is_active,
                "expected_revision": target.revision,
            }
            if target
            else None
        )
    elif (
        target is not None
        and form.data.get("expected_revision") != str(target.revision)
        and services.CHANGED not in form.non_field_errors()
    ):
        form.add_error(None, services.CHANGED)
    title = "Edit export target" if target else "New export target"
    list_url = reverse("outbound:targets")
    return render(
        request,
        "outbound/target_form.html",
        {
            **roles,
            "page_title": title,
            "submit_label": "Save changes" if target else "Create export target",
            "form": form,
            "object": target,
            "crumbs": [(TARGETS, list_url), (title, None)],
            "cancel_url": list_url,
        },
    )


@transaction.non_atomic_requests
@login_required
@require_GET
def message_list(request):
    with one_reading():
        reader = reading_account(request)
        return list_response(
            request,
            queryset=selectors.messages_of(reader),
            columns=MESSAGE_COLUMNS,
            default_sort="-queued",
            **MESSAGE_FILTERS,
            present=selectors.with_labels,
            template="outbound/messages.html",
            title=MESSAGES,
            placeholder="Report version",
            inline=("status", "target"),
            extra=menu_reading(request, reader),
        )


def _message(reader, pk):
    found = selectors.messages_of(reader).filter(pk=pk).first()
    if found is None:
        raise Http404("No such outbound message.")
    return selectors.with_labels([found])[0]


def _history(chain):
    """What happened to a version on its way to one target, over every resend, oldest first."""
    entries = []
    for row in chain:
        entries.append(
            {
                "title": "Resent" if row.resends_id else "Queued when the report was signed",
                "at": row.queued_at,
                "actor": row.resent_by,
                "reason": row.resend_reason,
                "detail": "",
            }
        )
        if row.status != Status.WAITING:
            tries = f"{row.attempts} attempt{'' if row.attempts == 1 else 's'}"
            entries.append(
                {
                    "title": row.get_status_display(),
                    "at": row.last_attempt_at or row.queued_at,
                    "actor": None,
                    "reason": "",
                    "detail": f"{row.get_not_sent_reason_display()}."
                    if row.not_sent_reason
                    else " ".join(filter(None, (f"After {tries}.", row.problem))),
                }
            )
    return entries


@transaction.non_atomic_requests
@login_required
@require_GET
def message(request, pk):
    with one_reading():
        reader = reading_account(request)
        found = _message(reader, pk)
        context = {
            "page_title": f"Outbound message for {found.version.number}",
            "crumbs": [(MESSAGES, reverse("outbound:messages")), (found.version.number, None)],
            "message": found,
            "later": getattr(found, "resent_as", None),
            "can_resend": services.refusal(found) is None,
            "history": _history(selectors.chain(found)),
            **menu_reading(request, reader),
        }
    return render(request, "outbound/message.html", context)


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def resend(request, pk):
    require_keeper(request.user)
    form = ResendForm(request.POST) if request.method == "POST" else None
    again = []
    if (
        form is not None
        and form.is_valid()
        and _save(
            form,
            lambda data: again.append(
                services.resend(actor=request.user, message_id=pk, reason=data["reason"])
            ),
        )
    ):
        messages.success(request, "Message queued again.")
        return redirect("outbound:message", pk=again[0].pk)
    with one_reading():
        reader = reading_account(request)
        found = _message(reader, pk)
        if form is None and (refused := services.refusal(found)):
            messages.info(request, refused)
            return redirect("outbound:message", pk=pk)
        title = "Resend message"
        url = reverse("outbound:message", args=[pk])
        context = {
            "page_title": title,
            "submit_label": title,
            "form": form or ResendForm(),
            "message": found,
            "crumbs": [
                (MESSAGES, reverse("outbound:messages")),
                (found.version.number, url),
                (title, None),
            ],
            "cancel_url": url,
            **menu_reading(request, reader),
        }
    return render(request, "outbound/resend_form.html", context)
