"""Review, link or withdraw one pair without leaving unsaved diagnosis text behind."""

from collections import defaultdict
from dataclasses import dataclass

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from cases.models import Case, case_label
from core import access
from core.concurrency import one_reading, reading_account
from core.forms import StyledForm
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information

from . import case_relations
from .models import MAX_REASON, PreviousCaseRelation, RelationAction
from .previous_cases import case_link, check_previous_open


class RelationForm(StyledForm, forms.Form):
    seen = forms.CharField(widget=forms.HiddenInput, max_length=200)
    action = forms.ChoiceField(choices=RelationAction.choices, widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason",
        max_length=MAX_REASON,
        help_text=case_relations.REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    patient_information_fields = {"reason"}


@dataclass(frozen=True)
class HistoryItem:
    label: str
    at: object
    by: str
    reason: str


def _read(request, pk, prior_pk):
    reader = reading_account(request)
    if request.method == "GET":
        check_previous_open(request, reader, prior_pk, source_id=pk)
    try:
        reading = case_relations.read_relation(reader, pk, prior_pk)
    except ValidationError as exc:
        raise Http404(case_relations.NOT_OFFERED) from exc
    return reader, reading


def _page(request, pk, prior_pk, *, form=None, error=None):
    with one_reading():
        reader, reading = _read(request, pk, prior_pk)
        case, prior = reading.case, reading.prior
        state = {"seen": case_relations.evidence(reader, reading), "action": reading.action}
        if form is None:
            form = RelationForm(initial=state)
        linking = reading.action == RelationAction.LINK
        title = "Link previous case" if linking else "Withdraw previous-case link"
        case_url = reverse("signout:case", args=[case.pk])
        context = {
            "page_title": title,
            "crumbs": [(case.number, case_url), (title, None)],
            "form": form,
            "form_errors": error.messages if error is not None else (),
            "submit_label": "Save link" if linking else "Withdraw link",
            "cancel_url": case_url,
            "case_label": case_label(case.number, case.is_demonstration),
            "prior_label": case_label(prior.number, prior.is_demonstration),
            **menu_reading(request, reader),
        }
        snapshot = case_relations.pair_link_index(reader, reading)
    histories, confirmation = _recorded_items(request, reader, snapshot)
    context["history"] = reversed(histories.get(prior.pk, ()))
    context["confirm_link_history"] = confirmation
    for peer in (case, prior):
        access.note(request, AccessKind.RECORD, target=Case(pk=peer.pk), patient_id=peer.patient_id)
    return render(request, "signout/previous_relation.html", context)


def _recorded_items(request, reader, snapshot):
    if snapshot is None:
        return {}, None
    rows, confirm = case_relations.recorded_link_events(request, reader, snapshot)
    if confirm:
        query = {}
        if request.method == "GET" and "previous_claim" in request.GET:
            # The opening check already validated these values in the page's reading.
            query = {name: request.GET[name] for name in ("previous_from", "previous_claim")}
        target = reverse(
            request.resolver_match.view_name, kwargs=request.resolver_match.kwargs, query=query
        )
        return {}, reverse("account-confirm-reveal", query={"next": target})
    by_prior = defaultdict(list)
    for pk, prior_id, original_patient, action, at, username, reason in rows:
        by_prior[prior_id].append(HistoryItem(RelationAction(action).label, at, username, reason))
        access.note(
            request,
            AccessKind.HISTORY,
            target=PreviousCaseRelation(pk=pk),
            patient_id=original_patient,
        )
    return by_prior, None


def recorded_link_panel(request, reader, snapshot):
    """Shape the case review panel and note every history entry returned with it."""
    if snapshot is None:
        return {}
    by_prior, confirmation = _recorded_items(request, reader, snapshot)
    if confirmation:
        return {"confirm_link_history": confirmation}
    links = []
    for item in snapshot.rows:
        peer = item.case
        history = by_prior.get(peer.pk)
        if not history:
            continue
        links.append(
            {
                "number": case_label(peer.number, peer.is_demonstration),
                "url": case_link("signout:case", snapshot.anchor, item, args=[peer.pk]),
                "events": history,
                "state": history[-1].label,
            }
        )
        access.note(request, AccessKind.RECORD, target=Case(pk=peer.pk), patient_id=peer.patient_id)
    return {"recorded_links": links}


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def previous_relation(request, pk, prior_pk):
    if request.method == "GET":
        return _page(request, pk, prior_pk)
    form = RelationForm(request.POST)
    if not form.is_valid():
        return _page(request, pk, prior_pk, form=form)
    try:
        case_relations.change_relation(
            actor=request.user, case_id=pk, prior_id=prior_pk, **form.cleaned_data
        )
    except ValidationError as exc:
        # A stale confirmation gets a freshly reviewed action, without carrying over its reason.
        return _page(request, pk, prior_pk, error=exc)
    linking = form.cleaned_data["action"] == RelationAction.LINK
    messages.success(
        request, "Previous case linked." if linking else "Previous-case link withdrawn."
    )
    if not linking:
        # A withdrawal can end the only action left for a pair whose case types changed.
        with one_reading():
            reader = reading_account(request)
            try:
                case_relations.read_relation(reader, pk, prior_pk)
            except PermissionDenied, ValidationError:
                return redirect("signout:case", pk=pk)
    return redirect("signout:previous-relation", pk=pk, prior_pk=prior_pk)
