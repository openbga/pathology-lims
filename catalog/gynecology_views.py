"""Staff reference lists and keeper-only gynecologic release settings."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe

from accounts.roles import require_staff
from core.concurrency import one_reading, reading_account
from core.forms import SearchFilter
from core.lab_profile_views import menu_reading
from core.lists import list_response, return_list_params

from . import forms, gynecology, selectors, services
from .models import GynecologyAuthority, GynecologyChoice, GynecologyKind
from .permissions import can_keep_catalog, require_catalog_keeper
from .views import _contention, _errors, _posted_revision

SECTION = "Reference data"
CHOICES = "Gynecologic choices"
AUTHORITY = "Cytotechnologist release authority"
CHOICE_LIST = "catalog:gynecology-choice-list"
AUTHORITY_LIST = "catalog:gynecology-authority-list"


@login_required
@require_safe
@transaction.non_atomic_requests
def choice_list(request):
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        keeper = can_keep_catalog(reader)
        return list_response(
            request,
            queryset=GynecologyChoice.objects.all(),
            columns={
                "wording": "wording",
                "kind": "kind",
                "code": "code",
                "position": ("position", "wording"),
                "is_active": "is_active",
            },
            default_sort="position",
            form_class=forms.GynecologyChoiceFilter,
            search_fields=("wording", "code"),
            filter_fields={"kind": "kind"},
            template="catalog/gynecology_choice_list.html",
            title=SECTION,
            inline=("kind", "active"),
            placeholder="Wording or code",
            extra={
                "grid": "catalog.gynecology_choices",
                "create_url": reverse("catalog:gynecology-choice-create") if keeper else None,
                "authority_url": reverse(AUTHORITY_LIST) if keeper else None,
                **menu_reading(request, reader),
            },
        )


@login_required
@require_safe
@transaction.non_atomic_requests
def choice_detail(request, pk):
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        choice = get_object_or_404(GynecologyChoice, pk=pk)
        keeper = can_keep_catalog(reader)
        context = {
            "page_title": choice.wording,
            "choice": choice,
            "interpretation": choice.kind == GynecologyKind.INTERPRETATION,
            "list_url": reverse(
                CHOICE_LIST, query=return_list_params(request, forms.GynecologyChoiceFilter)
            ),
            "can_keep_catalog": keeper,
            **menu_reading(request, reader),
        }
    return render(request, "catalog/gynecology_choice_detail.html", context)


@login_required
@require_safe
@transaction.non_atomic_requests
def choice_history(request, pk):
    with one_reading():
        reader = reading_account(request)
        require_catalog_keeper(reader)
        choice = get_object_or_404(GynecologyChoice, pk=pk)
        context = {
            "page_title": "Revision history",
            "choice": choice,
            "interpretation": choice.kind == GynecologyKind.INTERPRETATION,
            "choice_url": reverse("catalog:gynecology-choice-detail", args=[pk]),
            "history": list(choice.revisions.select_related("created_by").order_by("sequence")),
            **menu_reading(request, reader),
        }
    return render(request, "catalog/gynecology_choice_history.html", context)


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.non_atomic_requests
def choice_form(request, pk=None):
    with one_reading():
        actor = reading_account(request)
        require_catalog_keeper(actor)
        choice = get_object_or_404(GynecologyChoice, pk=pk) if pk is not None else None
        roles = menu_reading(request, actor)
    data = request.POST if request.method == "POST" else None
    list_url = reverse(CHOICE_LIST)
    crumbs = [(SECTION, None), (CHOICES, list_url)]
    if choice:
        title = "Edit gynecologic choice"
        submit = "Save changes"
        choice_url = reverse("catalog:gynecology-choice-detail", args=[pk])
        cancel_url = choice_url
        revision = choice.revision
        wording = choice.wording
        form = forms.GynecologyChoiceEditForm(
            data, instance=choice, initial={"expected_revision": revision}
        )
        crumbs.append((wording, choice_url))
    else:
        title = "New gynecologic choice"
        submit = "Create gynecologic choice"
        cancel_url = list_url
        form = forms.GynecologyChoiceForm(data)

    if form.is_bound:
        if form.is_valid():
            try:
                if choice:
                    saved = gynecology.update_choice(actor=actor, choice_id=pk, **form.cleaned_data)
                    messages.success(request, "Changes recorded with their reason.")
                else:
                    saved = gynecology.create_choice(actor=actor, **form.cleaned_data)
                    messages.success(request, f"{saved.wording} added.")
            except ValidationError as exc:
                _errors(form, exc)
            except DatabaseError as exc:
                _contention(form, exc)
            else:
                return redirect("catalog:gynecology-choice-detail", pk=saved.pk)
        elif choice and _posted_revision(form) not in (None, revision):
            form.add_error(None, services.CHANGED[GynecologyChoice])

    return render(
        request,
        "catalog/gynecology_choice_form.html",
        {
            "page_title": title,
            "form": form,
            "object": choice,
            "crumbs": [*crumbs, (title, None)],
            "cancel_url": cancel_url,
            "submit_label": submit,
            **roles,
        },
    )


@login_required
@require_safe
@transaction.non_atomic_requests
def authority_list(request):
    with one_reading():
        reader = reading_account(request)
        require_catalog_keeper(reader)
        return list_response(
            request,
            queryset=selectors.gynecology_authority_people(),
            columns={
                "name": ("last_name", "first_name", "username"),
                "status": "release_granted",
                "eligibility": "release_eligible",
            },
            default_sort="name",
            form_class=SearchFilter,
            search_fields=("first_name", "last_name", "username"),
            template="catalog/gynecology_authority_list.html",
            title=AUTHORITY,
            placeholder="Name or username",
            extra={"grid": "catalog.gynecology_authority", **menu_reading(request, reader)},
        )


@login_required
@require_safe
@transaction.non_atomic_requests
def authority_detail(request, pk):
    with one_reading():
        reader = reading_account(request)
        require_catalog_keeper(reader)
        person = get_object_or_404(selectors.gynecology_authority_people(), pk=pk)
        granted = person.release_granted
        action = "withdraw" if granted else "grant" if person.release_eligible else None
        context = {
            "page_title": person.get_full_name() or person.get_username(),
            "person": person,
            "history": list(
                GynecologyAuthority.objects.filter(user_id=pk)
                .select_related("created_by")
                .order_by("sequence")
            ),
            "authority_url": reverse(
                AUTHORITY_LIST, query=return_list_params(request, SearchFilter)
            ),
            "action_url": reverse(f"catalog:gynecology-authority-{action}", args=[pk])
            if action
            else None,
            **menu_reading(request, reader),
        }
    return render(request, "catalog/gynecology_authority_detail.html", context)


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@transaction.non_atomic_requests
def authority_form(request, pk, *, granted):
    data = request.POST if request.method == "POST" else None
    with one_reading():
        actor = reading_account(request)
        require_catalog_keeper(actor)
        person = selectors.gynecology_authority_people().filter(pk=pk).first()
        roles = menu_reading(request, actor)
    if person is None and data is None:
        raise Http404
    list_url = reverse(AUTHORITY_LIST)
    person_url = reverse("catalog:gynecology-authority-detail", args=[pk]) if person else list_url
    crumbs = [(SECTION, None), (CHOICES, reverse(CHOICE_LIST)), (AUTHORITY, list_url)]
    if person:
        crumbs.append((person.get_full_name() or person.get_username(), person_url))
    revision = person.release_sequence if person and person.release_sequence else 0
    title = "Grant release authority" if granted else "Withdraw release authority"
    form = forms.GynecologyAuthorityForm(data, initial={"expected_revision": revision})
    if not form.is_bound and (
        granted == bool(person.release_granted) or (granted and not person.release_eligible)
    ):
        messages.error(request, "This action is no longer available. Review the current authority.")
        return redirect(person_url)
    if form.is_bound and person is None:
        form.add_error(
            None, "This person is no longer available for this action. Review the current list."
        )
    elif form.is_bound and form.is_valid():
        try:
            gynecology.decide_authority(
                actor=actor, user_id=pk, granted=granted, **form.cleaned_data
            )
        except ValidationError as exc:
            _errors(form, exc)
        except DatabaseError as exc:
            _contention(form, exc)
        else:
            messages.success(
                request, "Release authority granted." if granted else "Release authority withdrawn."
            )
            return redirect(person_url)
    return render(
        request,
        "catalog/gynecology_authority_form.html",
        {
            "page_title": title,
            "form": form,
            "person": person,
            "grant": granted,
            "withdraw": not granted,
            "unavailable": person is None,
            "crumbs": [*crumbs, (title, None)],
            "cancel_url": person_url,
            **roles,
        },
    )
