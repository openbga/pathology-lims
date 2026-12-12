"""Management pages keep the scope and the snippet's history in one reading."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from core.concurrency import one_reading, reading_account
from core.lists import list_response, return_list_params

from .forms import EditSnippetForm, NewSnippetForm, RetireSnippetForm, SnippetFilter
from .models import Snippet
from .permissions import require_management
from .selectors import manageable, with_current
from .services import STALE, create_snippet, retire_snippet, update_snippet

TITLE = "Text snippets"
SORT_COLUMNS = {
    "code": "code",
    "target": "target",
    "scope": "owner_id",
    "procedure": "procedure__name",
    "status": "current_retired",
}


def _filter_status(queryset, cleaned):
    if status := cleaned.get("status"):
        queryset = queryset.filter(current_retired=(status == "retired"))
    return queryset


@login_required
@require_safe
def snippet_list(request):
    with one_reading():
        account = reading_account(request)
        return list_response(
            request,
            queryset=with_current(manageable(account)).select_related("procedure"),
            columns=SORT_COLUMNS,
            default_sort="code",
            form_class=SnippetFilter,
            search_fields=("code",),
            filter_fields={"target": "target"},
            refine=_filter_status,
            template="snippets/list.html",
            title=TITLE,
            placeholder="Snippet code",
            inline=("target", "status"),
            extra={"create_url": reverse("snippets:create")},
        )


def _snippet(account, pk):
    return get_object_or_404(manageable(account).select_related("procedure"), pk=pk)


@login_required
@require_safe
def snippet_detail(request, pk):
    with one_reading():
        account = reading_account(request)
        snippet = _snippet(account, pk)
        revisions = list(snippet.revisions.select_related("recorded_by").order_by("sequence"))
        current = revisions[-1]
        history = []
        for index, revision in enumerate(revisions):
            if index == 0:
                title = "Snippet created"
            elif revision.retired:
                title = "Snippet retired"
            else:
                title = "Text changed"
            history.append(
                {"title": title, "revision": revision, "show_text": not revision.retired}
            )
        return render(
            request,
            "snippets/detail.html",
            {
                "page_title": f"/{snippet.code}",
                "snippet": snippet,
                "current": current,
                "history": history,
                "list_url": reverse(
                    "snippets:list", query=return_list_params(request, SnippetFilter)
                ),
            },
        )


@sensitive_variables()
def _save(form, operation, /, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except Snippet.DoesNotExist as exc:
        raise Http404 from exc
    except ValidationError as exc:
        if hasattr(exc, "error_dict"):
            for name, errors in exc.error_dict.items():
                form.add_error(name if name in form.fields else None, errors)
        else:
            form.add_error(None, exc)
    except DatabaseError as exc:
        if getattr(exc.__cause__, "sqlstate", None) not in {"40P01", "40001"}:
            raise
        form.add_error(None, STALE)
    return None


def _new_form(request):
    with one_reading():
        scopes = require_management(reading_account(request))
    return NewSnippetForm(request.POST if request.method == "POST" else None, scopes=scopes)


@login_required
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters()
def snippet_create(request):
    form = _new_form(request)
    if form.is_bound and form.is_valid():
        try:
            snippet = _save(form, create_snippet, request.user, **form.details())
        except PermissionDenied:
            # The actor may still manage snippets under a different scope. Refresh the choices
            # without replacing the scope they submitted or trying a second write.
            form = _new_form(request)
            if form.is_valid():
                form.add_error(None, "Your access changed. Review your choices and save again.")
        else:
            if snippet is not None:
                messages.success(request, "Snippet created.")
                return redirect("snippets:detail", pk=snippet.pk)
    list_url = reverse("snippets:list")
    return render(
        request,
        "snippets/form.html",
        {
            "form": form,
            "page_title": "New snippet",
            "submit_label": "Create snippet",
            "cancel_url": list_url,
            "crumbs": [(TITLE, list_url), ("New snippet", None)],
        },
    )


@sensitive_variables()
def _change(request, pk, *, retiring):
    with one_reading():
        account = reading_account(request)
        snippet = _snippet(account, pk)
        current = snippet.revisions.first()
    detail_url = reverse("snippets:detail", kwargs={"pk": pk})
    initial = {"expected_revision": current.sequence}
    if retiring:
        form_class = RetireSnippetForm
        operation, title, submit = retire_snippet, "Retire snippet", "Retire snippet"
        success = "Snippet retired."
    else:
        form_class = EditSnippetForm
        operation, title, submit = update_snippet, "Edit snippet", "Save changes"
        initial["text"] = current.text
        success = "Snippet text changed."
    form = form_class(request.POST if request.method == "POST" else None, initial=initial)
    if form.is_bound and form.is_valid():
        revision = _save(form, operation, account, snippet_id=pk, **form.cleaned_data)
        if revision is not None:
            messages.success(request, success)
            return redirect(detail_url)
    elif form.is_bound and form.cleaned_data.get("expected_revision", current.sequence) != (
        current.sequence
    ):
        form.add_error(None, STALE)
    return render(
        request,
        "snippets/form.html",
        {
            "form": form,
            "page_title": title,
            "submit_label": submit,
            "retiring": retiring,
            "retired": current.retired,
            "snippet": snippet,
            "cancel_url": detail_url,
            "crumbs": [
                (TITLE, reverse("snippets:list")),
                (f"/{snippet.code}", detail_url),
                (title, None),
            ],
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters()
def snippet_edit(request, pk):
    return _change(request, pk, retiring=False)


@login_required
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters()
def snippet_retire(request, pk):
    return _change(request, pk, retiring=True)
