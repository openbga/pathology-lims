"""A case's Bill-to and coverage page: billing staff record and change the details there.

The form shows the fields that hold patient information (billing.models.MARKED) only to an account
holding Can view patient information. For that account, opening the form while any of them is
recorded, or drawing it again after a refused save, is a reveal of the patient: decided
(core.reveal_confirmation.may_reveal) in the page's transaction, after the account is held and
before anything is read, and noted as one (core.access). Otherwise the page is noted as a read of
the case. A save goes to billing.services, which checks everything again under its locks.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.acting import hold_actor
from cases.models import Case
from cases.selectors import case_records
from catalog.views import _contention, _errors
from core import access, reveal_confirmation, reveal_confirmation_views
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information, may_view

from . import services
from .forms import DetailsForm
from .models import EDITABLE, MARKED, BillingDetails
from .permissions import require_biller
from .selectors import history

TITLE = "Bill-to and coverage"
WITHHELD = (
    "Member numbers, subscribers, their relationship to the patient and the authorization "
    "reference are patient information: they need Can view patient information. Saving here "
    "keeps them as they are."
)
CANCELLED = "This case is cancelled, so its bill-to and coverage details no longer change."
CAPABILITY_CHANGED = (
    "Your access to patient information changed after the form opened. Review the details as "
    "they are now and save again."
)


def _case(reader, case_id):
    found = (
        case_records(reader)
        .filter(pk=case_id)
        .values_list("pk", "number", "is_demonstration", "patient_id", "cancelled_at", named=True)
        .first()
    )
    if found is None:
        raise Http404("No such case.")
    return found


def _initial(details):
    if details is None:
        return {"expected_revision": 0}
    return {"expected_revision": details.revision, **{n: getattr(details, n) for n in EDITABLE}}


def _recorded(details):
    """The marked fields that hold a value, by label, for the page of an account that may not see
    them: whether each is recorded, never what it holds."""
    if details is None:
        return ()
    fields = DetailsForm(viewer=True).fields
    return tuple(
        (
            f"Secondary coverage, {fields[name].label.lower()}"
            if name.startswith("secondary_")
            else fields[name].label,
            bool(getattr(details, name)),
        )
        for name in MARKED
    )


@handles_patient_information
@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def details(request, case_id):
    require_biller(request.user)
    back = reverse("cases:detail", args=[case_id])
    form = None
    if request.method == "POST":
        form = DetailsForm(request.POST, viewer=may_view(request.user))
        if form.is_valid():
            data = form.cleaned_data
            try:
                services.record_details(
                    actor=request.user,
                    case_id=case_id,
                    expected_revision=data["expected_revision"],
                    reason=data["reason"],
                    **form.details(),
                )
            except PermissionDenied:
                # Can view patient information ended (or the role) after the form was drawn: the
                # form is drawn again below for the account as it is now, or the role is refused.
                form.viewer = None
            except ValidationError as exc:
                _errors(form, exc)
            except DatabaseError as exc:
                _contention(form, exc)
            else:
                messages.success(request, "Bill-to and coverage details saved.")
                return redirect(back)
    with transaction.atomic():
        reader = hold_actor(request.user)
        if reader is None:
            raise PermissionDenied("Your role does not permit this action.")
        require_biller(reader)
        viewer = may_view(reader)
        case = _case(reader, case_id)
        stored = BillingDetails.objects.filter(case_id=case.pk).first()
        open_case = case.cancelled_at is None
        # Only a form drawn from what is stored shows the stored values: a refused save is drawn
        # again with what was typed, and reveals nothing.
        from_stored = form is None or form.viewer != viewer
        revealing = (
            from_stored
            and open_case
            and viewer
            and stored is not None
            and any(getattr(stored, n) for n in MARKED)
        )
        if revealing and not reveal_confirmation.may_reveal(request):
            return reveal_confirmation_views.ask(request)
        if from_stored:
            # A form drawn for a capability the account no longer holds (or now holds) is drawn
            # again from what is stored.
            refused = CAPABILITY_CHANGED if form is not None else ""
            form = DetailsForm(initial=_initial(stored), viewer=viewer)
        else:
            refused = ""
            if services.CHANGED not in form.non_field_errors():
                # A form refused by its own checks, drawn before someone else saved the details.
                posted = form.cleaned_data.get("expected_revision")
                if posted is not None and posted != (stored.revision if stored else 0):
                    form.add_error(None, services.CHANGED)
        roles = menu_reading(request, reader)
        number = case.number + (" (demonstration)" if case.is_demonstration else "")
        response = render(
            request,
            "billing/details.html",
            {
                **roles,
                "page_title": f"{TITLE} · {number}",
                "case": case,
                "form": form if open_case else None,
                "blocked": "" if open_case else CANCELLED,
                "refused": refused,
                "withheld": "" if viewer else WITHHELD,
                "recorded": () if viewer else _recorded(stored),
                "stored": stored,
                "history": history(stored),
                "submit_label": "Save details",
                "cancel_url": back,
                "crumbs": [("Cases", reverse("cases:list")), (case.number, back), (TITLE, None)],
            },
        )
    target = stored if revealing else Case(pk=case.pk)
    access.note(
        request,
        AccessKind.REVEALED if revealing else AccessKind.RECORD,
        target=target,
        patient_id=case.patient_id,
    )
    return response
