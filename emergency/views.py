"""Emergency access pages: start a use on a case (with a reason and Confirm it is you), end it,
the list of uses and one use's page with its review (the Administrator role), and the laboratory's
settings (the Administrator role, from Security settings).

Every page is drawn in one reading (core.concurrency.one_reading) with the account read in it: the
access decision and everything the page shows come from that reading. A form sent is decided by
emergency.services, which holds the acting account and reads again under its locks; a refusal
draws the page again from a new reading, with what was typed kept (passwords aside).

Start page. A case the account may not open answers 404; an account that may not use emergency
access, 403. A reader who holds "Can view patient information", or has a use in force on the case,
is told so and offered no form; so is one when the laboratory has not set emergency access up (no
time limit). A form sent is checked for access before its password, and one with nothing left to
start (a use in force, the capability, emergency access not set up, settings changed since the page
was drawn) checks no password: it returns to the case or draws the page again.

What these pages show: the case number (marked for a demonstration record), the person by name,
username and roles as they stood, times, the reason chosen and the reason in the person's own words
(narrative, written by staff who were asked to leave patient information out), and what kinds of
reads the use gave. Never a patient's details.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from accounts.roles import require_role, require_staff
from cases.models import Case, case_label
from cases.selectors import case_facts
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import _service_errors, menu_reading
from core.lists import list_response
from patients.permissions import reading_may_see

from . import access, selectors, services
from .forms import ReviewForm, SettingsForm, StartForm, UseFilter
from .models import EmergencyUse


def _local(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%d %H:%M %Z")


def _case_url(pk):
    return reverse("cases:detail", args=[pk])


# Starting ------------------------------------------------------------------------------------


def _typed(request):
    """What was typed in a form sent with nothing left to start, to show again if the page offers
    the form after all: the reason and the explanation, never a confirmation field."""
    return {name: request.POST.get(name, "") for name in ("reason", "explanation")}


def _unsaved(request):
    """What a person sent on a form whose action is no longer offered (settings switched off, a use
    started in another tab, the capability given meanwhile): their own words, shown back once in
    this answer so they can keep them, and never saved or kept."""
    if request.method != "POST":
        return None
    words = {name: str(request.POST.get(name, "")).strip() for name in ("reason", "explanation")}
    return words if any(words.values()) else None


def _draw_start(request, pk, form=None, initial=None, error=None):
    from jobs.outbox import mail_enabled

    with one_reading():
        account = reading_account(request)
        require_staff(account)
        facts = case_facts(account, pk, clinical=True)
        if facts is None:
            raise Http404("No such case.")
        roles = menu_reading(request, account)
        reading = {"roles": roles["user_roles"], "capabilities": roles["user_capabilities"]}
        if not access.reading_is_eligible(account, **reading):
            raise PermissionDenied(services.NOT_ELIGIBLE)
        viewer = reading_may_see(reading["roles"], reading["capabilities"])
        grant = access.page_grant(account, pk, viewer=viewer, **reading)
        row = access.settings_row()
        set_up = access.is_set_up(row)
        offer = grant is None and set_up
        revision = services.revision_of(row)
        if offer and form is None:
            # Drawn in the reading, so the reasons and the confirmation fields it asks for match
            # the settings and the account as read.
            form = StartForm(
                initial={**(initial or {}), "settings_revision": revision}, reasons=row.reasons
            )
        elif offer:
            # A refused form, drawn again: the reasons and the claim as this reading holds them,
            # so the next start is decided under the settings the person now sees.
            form.fields["reason"].choices = [(reason, reason) for reason in row.reasons]
            if form.is_bound:
                form.data = form.data.copy()
                form.data["settings_revision"] = str(revision)
        number = case_label(facts.number, facts.is_demonstration)
        context = {
            "page_title": f"Emergency access: {facts.number}",
            "number": number,
            "case_url": _case_url(pk),
            "form": form if offer else None,
            # Why a form sent with nothing it could start was drawn again (settings changed).
            "refusal": error if offer else None,
            "holds": grant == access.BY_CAPABILITY,
            "use": access.use_of(grant),
            "not_set_up": grant is None and not set_up,
            "minutes": row.minutes if set_up else None,
            "demonstration_settings": set_up and row.is_demonstration,
            "told": services.roles_text(row.notify_roles) if set_up else "",
            "told_count": len(row.notify_roles) if set_up else 0,
            # The notice is sent only where the deployment sends email (jobs.outbox).
            "mail_on": mail_enabled(),
            # The person's own words when no form is offered any more (EA-08).
            "unsaved": None if offer else _unsaved(request),
            "crumbs": [
                ("Cases", reverse("cases:list")),
                (number, _case_url(pk)),
                ("Emergency access", None),
            ],
            **roles,
        }
        response = render(request, "emergency/start.html", context)
    return response


@transaction.non_atomic_requests  # one_reading and the service open their own transactions
@never_cache  # a refused form shows what was typed again
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def start(request, case_pk):
    require_staff(request.user)
    if request.method != "POST":
        return _draw_start(request, case_pk)
    # Access is decided before the form checks a password (accounts.confirmation): a request
    # refused here checks none. So is a form with nothing left to start: it checks no password
    # either.
    with one_reading():
        account = reading_account(request)
        if case_facts(account, case_pk, clinical=True) is None:
            raise Http404("No such case.")
        if not access.is_eligible(account):
            raise PermissionDenied(services.NOT_ELIGIBLE)
        from core.patient_information import may_view

        holds = may_view(account)
        use = access.use_in_force(account, case_pk)
        row = access.settings_row()
        set_up = access.is_set_up(row)
        revision = services.revision_of(row)
    if holds or not set_up or use is not None:
        # Nothing left to start: the page says why and shows the person's words back.
        return _draw_start(request, case_pk, initial=_typed(request))
    if request.POST.get("settings_revision", "") != str(revision):
        return _draw_start(
            request, case_pk, initial=_typed(request), error=services.SETTINGS_CHANGED_SINCE
        )
    form = StartForm(request.POST.copy(), reasons=row.reasons)
    if form.is_valid():
        try:
            use = services.start(
                actor=request.user,
                case_id=case_pk,
                reason=form.cleaned_data["reason"],
                explanation=form.cleaned_data["explanation"],
                settings_revision=form.cleaned_data["settings_revision"],
            )
        except Case.DoesNotExist:
            raise Http404("No such case.") from None
        except services.AlreadyInForce:
            # Drawn again with the person's words: as a form should the other use have ended
            # meanwhile, or shown back once when none is offered (EA-20).
            return _draw_start(request, case_pk, initial=_typed(request))
        except ValidationError as exc:
            _service_errors(form, exc)
        else:
            messages.success(
                request,
                "Emergency access started. You can reveal this case's patient information until "
                f"{_local(use.ends_at)}.",
            )
            return redirect(_case_url(case_pk))
    return _draw_start(request, case_pk, form=form)


@never_cache
@login_required
@require_POST
def end(request, pk):
    """End the person's own use now, and return to its case."""
    require_staff(request.user)
    try:
        ending = services.end(actor=request.user, use_id=pk)
    except EmergencyUse.DoesNotExist:
        raise Http404("No such use of emergency access.") from None
    except ValidationError as exc:
        use = EmergencyUse.objects.filter(pk=pk, user_id=request.user.pk).first()
        if use is None:
            raise Http404("No such use of emergency access.") from None
        messages.info(request, " ".join(exc.messages))
        return redirect(_case_url(use.case_id))
    messages.success(request, "Emergency access ended. Its reveals stay recorded for review.")
    return redirect(_case_url(ending.use.case_id))


# The list of uses and one use's page (the Administrator role) ----------------------------------

COLUMNS = {
    "started": "started_at",
    "number": "pk",
    "case": "case__number",
    "person": "user_name",
}


def _refine(queryset, cleaned, reader):
    queryset = selectors.filtered(queryset, cleaned.get("status") or "")
    queryset = selectors.used_by(queryset, cleaned.get("used_by") or "", reader)
    text = (cleaned.get("q") or "").strip()
    if text:
        from django.db.models import Q

        queryset = queryset.filter(Q(case__number__icontains=text) | Q(user_username__iexact=text))
    return queryset


def _present(rows):
    shown = []
    for use in rows:
        shown.append(
            {
                "pk": use.pk,
                "number": use.number,
                "case_pk": use.case_id,
                "case": case_label(use.case_number, use.case_is_demonstration),
                "person": use.user_name,
                "username": use.user_username,
                "reason": use.reason,
                "started_at": use.started_at,
                "ended_at": use.ended_at,
                "in_force": use.in_force,
                "ended_early": use.ended_early,
                "authority_lost": use.authority_lost,
                "status": selectors.status_label(use),
                "is_demonstration": use.is_demonstration,
            }
        )
    return shown


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def use_list(request):
    with one_reading():
        reader = reading_account(request)
        require_role(reader, *services.REVIEW_ROLES)
        return list_response(
            request,
            queryset=selectors.uses(),
            columns=COLUMNS,
            default_sort="-started",
            form_class=UseFilter,
            filter_fields={},
            template="emergency/use_list.html",
            title="Emergency access",
            placeholder="Case number or username",
            inline=("status", "used_by"),
            extra=menu_reading(request, reader),
            refine=lambda queryset, cleaned: _refine(queryset, cleaned, reader),
            present=_present,
        )


def _draw_use(request, pk, form):
    with one_reading():
        account = reading_account(request)
        require_role(account, *services.REVIEW_ROLES)
        use = selectors.uses().filter(pk=pk).first()
        if use is None:
            raise Http404("No such use of emergency access.")
        own = use.user_id == account.pk
        reviewed = use.reviewed
        reviewable = not reviewed and not use.in_force and not own
        # A review refused because the use changed since the page was opened, shown where the form
        # is no longer offered.
        refusal = list(form.non_field_errors()) if form.is_bound and not reviewable else []
        # The reviewer's own words when the form is no longer offered (reviewed by someone else
        # meanwhile): shown back once, never saved.
        unsaved_note = (
            str(form.data.get("note", "")).strip() if form.is_bound and not reviewable else ""
        )
        if reviewable:
            # What this page shows this reviewer, issued signed by the service and carried by the
            # form (a refused form, drawn again, carries a fresh value, with the words kept).
            shown = services.review_evidence(use, account)
            if form.is_bound:
                form.data = form.data.copy()
                form.data["shown"] = shown
            else:
                form.initial["shown"] = shown
        number = case_label(use.case_number, use.case_is_demonstration)
        context = {
            "page_title": f"Emergency access {use.number}",
            "use": use,
            "case": number,
            "status": selectors.status_label(use),
            "review": use.review if reviewed else None,
            "own": own,
            "form": form if reviewable else None,
            "refusal": refusal,
            "unsaved_note": unsaved_note,
            "reveals": selectors.reveals(use),
            "list_url": reverse("emergency:list"),
            **menu_reading(request, account),
        }
        response = render(request, "emergency/use_detail.html", context)
    return response


@transaction.non_atomic_requests  # one_reading and the service open their own transactions
@never_cache  # a refused review shows what was typed again
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def use_detail(request, pk):
    """One use: who, when, why, what it revealed, and its review or the form to record one."""
    form = ReviewForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        require_role(request.user, *services.REVIEW_ROLES)
        if form.is_valid():
            try:
                services.record_review(
                    actor=request.user,
                    use_id=pk,
                    outcome=form.cleaned_data["outcome"],
                    note=form.cleaned_data["note"],
                    shown=form.cleaned_data["shown"],
                )
            except EmergencyUse.DoesNotExist:
                raise Http404("No such use of emergency access.") from None
            except ValidationError as exc:
                _service_errors(form, exc)
            else:
                messages.success(request, "Review recorded.")
                return redirect("emergency:use", pk=pk)
    return _draw_use(request, pk, form)


# The laboratory's settings (the Administrator role) ---------------------------------------------


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def settings_edit(request):
    """Set the time limit, who is told and the reasons to choose from, with a reason. The initial
    values and the revision the form carries come from one reading of the settings; a change saved
    in between is refused with the input kept."""
    from jobs import outbox

    require_role(request.user, *services.SETTINGS_ROLES)
    row = access.settings_row()
    form = SettingsForm(
        request.POST if request.method == "POST" else None,
        initial={
            "minutes": row.minutes if row else None,
            "notify_roles": list(row.notify_roles or []) if row else [],
            "reasons": list(row.reasons or []) if row else [],
            "expected_revision": services.revision_of(row),
        },
    )
    if request.method == "POST" and form.is_valid():
        try:
            services.save_settings(
                actor=request.user,
                minutes=form.cleaned_data["minutes"],
                notify_roles=form.cleaned_data["notify_roles"],
                reasons=form.cleaned_data["reasons"],
                expected_revision=form.cleaned_data["expected_revision"],
                reason=form.cleaned_data["reason"],
            )
        except ValidationError as exc:
            _service_errors(form, exc)
        else:
            messages.success(request, "Emergency access settings saved.")
            return redirect(reverse("security-settings") + "#emergency-access-heading")
    return render(
        request,
        "emergency/settings_form.html",
        {
            "page_title": "Edit emergency access settings",
            "form": form,
            "demonstration": bool(row and row.is_demonstration),
            "cancel_url": reverse("security-settings"),
            # The roles chosen are told only where the deployment sends email (jobs.outbox).
            "mail_on": outbox.mail_enabled(),
        },
    )
