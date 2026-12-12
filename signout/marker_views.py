"""Enter results on an ordinary marker slide or an exact, unissued signed-case completion."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.patient_information import handles_patient_information
from custody.material import valid_id

from . import marker_selectors, markers
from .marker_forms import MarkerResultForm, MarkerWithdrawalForm, editor_intent


def _read(request, pk, output):
    with one_reading():
        reader = reading_account(request)
        editor = marker_selectors.editor(reader, pk, **output)
        return reader, editor


def _destination(editor):
    if editor.target_number:
        return reverse(
            "reports:add_addendum",
            args=[editor.target_number],
            query={"completion": editor.row.completion_id},
        )
    return reverse("signout:case", args=[editor.case_id])


def _restart(request, editor, withdrawing):
    if editor is None:
        return reverse("cases:list"), "Open Cases"
    if withdrawing and editor.row.current:
        return request.path + "?withdraw=1", "Review the current result"
    return request.path, "Reopen the marker editor"


def _render(request, pk, output, withdrawing, *, token=None, refusal=None, changed=False):
    posted = request.method == "POST"
    with one_reading():
        reader = reading_account(request)
        editor = marker_selectors.editor(reader, pk, **output)
        available = editor is not None and (not withdrawing or editor.row.current is not None)
        roles = menu_reading(request, reader)
        if not posted and not available:
            raise Http404("No marker editor is available for this output.")
        if posted and (changed or not available or not constant_time_compare(editor.token, token)):
            restart, restart_label = _restart(request, editor, withdrawing)
            return render(
                request,
                "signout/marker_context_changed.html",
                {
                    "page_title": "Review the output again",
                    "restart": restart,
                    "restart_label": restart_label,
                    **roles,
                },
                status=409,
            )
        marker_selectors.note(request, reader, pk)
    if withdrawing:
        title = "Withdraw marker result"
    elif editor.row.current:
        title = "Correct marker result"
    else:
        title = "Record marker result"
    form_class = MarkerWithdrawalForm if withdrawing else MarkerResultForm
    form = form_class(request.POST if posted else None, editor=editor)
    if refusal is not None:
        errors = getattr(refusal, "message_dict", {None: refusal.messages})
        for name, entries in errors.items():
            form.add_error(name if name in form.fields else None, entries)
    destination = _destination(editor)
    return render(
        request,
        "signout/marker_editor.html",
        {
            "page_title": title,
            "crumbs": [
                ("Worklist", reverse("signout:worklist")),
                ("Add addendum" if editor.target_number else editor.case_number, destination),
                (title, None),
            ],
            "form": form,
            "form_heading": "Withdrawal" if withdrawing else "Result entry",
            "no_required_note": "reason" not in form.fields,
            "editor": editor,
            "withdrawing": withdrawing,
            "action": request.path + "?withdraw=1" if withdrawing else request.path,
            "withdraw_url": request.path + "?withdraw=1",
            "cancel_url": destination,
            "submit_label": "Withdraw result" if withdrawing else "Save marker result",
            **roles,
        },
        status=422 if posted else 200,
    )


def _edit(request, pk, **output):
    if not valid_id(pk):
        raise Http404
    action = request.GET.getlist("withdraw")
    withdrawing = action == ["1"]
    if action and not withdrawing:
        raise Http404
    if request.method == "GET":
        return _render(request, pk, output, withdrawing)

    tokens = request.POST.getlist("token")
    intents = request.POST.getlist("intent")
    token = tokens[0] if len(tokens) == 1 else ""
    reader, editor = _read(request, pk, output)
    if (
        editor is None
        or (withdrawing and editor.row.current is None)
        or not constant_time_compare(editor.token, token)
        or len(intents) != 1
        or not constant_time_compare(intents[0], editor_intent(token, withdrawing=withdrawing))
    ):
        return _render(request, pk, output, withdrawing, changed=True)

    form_class = MarkerWithdrawalForm if withdrawing else MarkerResultForm
    form = form_class(request.POST, editor=editor)
    if not form.is_valid():
        return _render(request, pk, output, withdrawing, token=token)

    service = markers.withdraw_result if withdrawing else markers.save_result
    try:
        values = form.cleaned_data.copy()
        values.pop("intent")
        service(actor=reader, case_id=pk, **output, **values)
    except PermissionDenied:
        return _render(request, pk, output, withdrawing, changed=True)
    except ValidationError as exc:
        return _render(
            request,
            pk,
            output,
            withdrawing,
            token=token,
            refusal=exc,
            changed=getattr(exc, "code", None) == "changed",
        )
    messages.success(request, "Marker result withdrawn." if withdrawing else "Marker result saved.")
    return redirect(_destination(editor))


@handles_patient_information
@never_cache
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def marker_slide(request, pk, slide_pk):
    return _edit(request, pk, slide_id=slide_pk)


@handles_patient_information
@never_cache
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def marker_completion(request, pk, completion_pk):
    return _edit(request, pk, completion_id=completion_pk)
