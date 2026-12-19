"""Browser step of the authorization code flow (ported from OpenBGA Lab Ops, assistants.consent).
Never redirect to an unverified address. The person signs in as always, with the second factor
their account needs, confirms it is them and approves a page that names the assistant, the host it
returns to (warning when that is their own computer) and what the assistant can read."""

import hashlib
import json
import re
import secrets
from urllib.parse import urlencode, urlsplit

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponseNotFound, HttpResponseRedirect
from django.shortcuts import render
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from accounts import confirmation
from core.concurrency import reading_account

from . import authorization, base
from .connection_forms import ConsentForm
from .models import Activity

PARAMETERS = {
    "client_id",
    "redirect_uri",
    "response_type",
    "code_challenge",
    "code_challenge_method",
    "state",
    "resource",
    "scope",
}
TITLE = "Connect an assistant"
REVIEW_SECONDS = 600
REVIEW = "assistant_consent"


def _problem(params, scope_ok):
    if params.keys() - PARAMETERS or not params.get("response_type"):
        return "invalid_request"
    if params["response_type"] != "code":
        return "unsupported_response_type"
    if not scope_ok:
        return "invalid_scope"
    if not params.get("resource"):
        return "invalid_request"
    if params["resource"] != base.resource():
        return "invalid_target"
    if params.get("code_challenge_method") != "S256" or not authorization.valid_challenge(
        params.get("code_challenge", "")
    ):
        return "invalid_request"
    return ""


@sensitive_variables()
def _return(request, client, params, **answer):
    answer["iss"] = base.origin()
    if "state" in params:
        answer["state"] = params["state"]
    # Use the registered address itself. The request can only select an exact match.
    uri = next((url for url in client.redirect_uris if url == params.get("redirect_uri")), None)
    if uri is None:
        return _refuse(request, client)
    separator = "&" if "?" in uri else "?"
    destination = uri + separator + urlencode(answer)
    # Browsers enforce the site's same-origin form policy across redirect chains.
    # End the POST here, then start a fresh navigation to the exact checked callback.
    if "text/html" in request.headers.get("Accept", ""):
        page = render(
            request,
            "assistants/consent_return.html",
            {
                "page_title": "Return to the assistant",
                "destination": destination,
                "host": urlsplit(uri).netloc,
            },
        )
        page["Refresh"] = f"0; url={destination}"
        return page
    return HttpResponseRedirect(destination)


def _refuse(
    request,
    client=None,
    *,
    params=None,
    error="invalid_request",
    recorded=False,
    account=False,
    spend=True,
):
    # A refused decision from the current approval page spends that page, whatever the cause.
    # spend=False: the POST did not prove it came from the current page (a stale tab, an expired
    # or forged page), so it must not spend the page the person may still be looking at.
    if request.method == "POST" and spend:
        request.session.pop(REVIEW, None)
    denied = error == "access_denied"
    if not recorded:
        with transaction.atomic():
            base.record(
                Activity.Action.REFUSAL,
                account=request.user,
                client_name=client.name if client else "",
                outcome=Activity.Outcome.DENIED if denied else Activity.Outcome.INVALID,
            )
    if params:
        return _return(request, client, params, error=error)
    # account: the person may not connect, so starting again from the assistant cannot help.
    context = {"page_title": TITLE, "account_refused": account}
    return render(request, "assistants/consent.html", context, status=400)


def _snapshot(client, offer, policy):
    """Bind the decision to the exact registration and permissions shown before confirmation."""
    fields = [
        policy.revision,
        client.name,
        client.registration_id,
        list(client.redirect_uris),
        list(offer.tools),
        list(offer.descriptions),
        list(offer.case_tools),
        list(offer.case_descriptions),
        list(offer.text_tools),
        list(offer.text_descriptions),
        list(offer.patient_tools),
        list(offer.patient_descriptions),
    ]
    # Keep other registered callback addresses out of the browser's hidden field.
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def authorize(request):
    response = _authorize(request)
    if "Location" in response or "Refresh" in response:
        response["Referrer-Policy"] = "no-referrer"
    else:
        # The confirmation form needs its same-origin POST for Django's CSRF check.
        response["Referrer-Policy"] = "same-origin"
    return response


@sensitive_variables()
def _authorize(request):
    from . import clients, registry

    policy = base.current_policy()
    if not policy.is_enabled or not request.is_secure() or not base.origin():
        return HttpResponseNotFound()
    account = reading_account(request)
    salt = f"assistants.consent:{account.pk}:{request.session.session_key}"
    submitted = request.method == "POST"
    if submitted:
        if request.GET or any(len(items) != 1 for _, items in request.POST.lists()):
            return _refuse(request, spend=False)
        approval = request.POST.get("approval", "")
        try:
            params, drawn, nonce = signing.loads(approval, salt=salt, max_age=REVIEW_SECONDS)
            if request.session.get(REVIEW) != nonce:
                return _refuse(request, spend=False)
        except signing.BadSignature:
            return _refuse(request, spend=False)
    else:
        # A repeated client, destination or state leaves no unambiguous return address.
        if any(len(request.GET.getlist(key)) > 1 for key in ("client_id", "redirect_uri", "state")):
            return _refuse(request)
        if re.search(r"%(?![0-9a-fA-F]{2})", request.META["QUERY_STRING"]):
            return _refuse(request)
        params = request.GET.dict()
        state = params.get("state", "")
        if len(state) > 2048 or any(not " " <= ch <= "~" for ch in state):
            return _refuse(request)
    client_id = params.get("client_id", "")
    try:
        # Fetch an assistant's metadata document only for a person who may connect.
        if not base.eligible(request.user, policy) and not clients.registered(client_id, policy):
            return _refuse(request, error="access_denied", account=True)
        client = clients.resolve(client_id, policy)
    except ValidationError:
        return _refuse(request)
    if not clients.redirect_allowed(client, params.get("redirect_uri", "")):
        return _refuse(request, client)
    if any(len(items) != 1 for _, items in request.GET.lists()):
        return _refuse(request, client, params=params)
    scope_ok = authorization.valid_scope(params.get("scope", authorization.READ_SCOPE))
    if error := _problem(params, scope_ok):
        return _refuse(request, client, params=params, error=error)
    if not base.eligible(request.user, policy):
        return _refuse(request, client, params=params, error="access_denied")
    offer = registry.offer(account, policy, client)
    snapshot = _snapshot(client, offer, policy)
    if submitted:
        if drawn != snapshot or request.POST.get("decision") == "deny":
            return _refuse(request, client, params=params, error="access_denied")
        if request.POST.get("decision") != "approve":
            return _refuse(request, client, params=params)
        form = ConsentForm(request.POST, offer=offer)
        allowed = {
            *form.fields,
            confirmation.PASSWORD_FIELD,
            confirmation.CODE_FIELD,
            "csrfmiddlewaretoken",
            "decision",
        }
        if request.POST.keys() - allowed or any(
            request.POST.get(choice, "on") != "on"
            for choice in ("case_work", "clinical_text", "patient_identity")
        ):
            return _refuse(request, client, params=params)
        if form.is_valid():
            case_work = bool(form.cleaned_data.get("case_work"))
            clinical_text = bool(form.cleaned_data.get("clinical_text"))
            patient_identity = bool(form.cleaned_data.get("patient_identity"))
            connection, code = authorization.approve(
                user=request.user,
                client=client,
                redirect_uri=params["redirect_uri"],
                challenge=params["code_challenge"],
                tools=offer.tools
                + (offer.case_tools if case_work else ())
                + (offer.text_tools if clinical_text else ())
                + (offer.patient_tools if patient_identity else ()),
                case_work=case_work,
                clinical_text=clinical_text,
                patient_identity=patient_identity,
                expected_revision=policy.revision,
            )
            if not connection:
                return _refuse(request, client, params=params, error="access_denied", recorded=True)
            request.session.pop(REVIEW, None)
            return _return(request, client, params, code=code)
    else:
        # Keep only a nonce for the newest approval page in this browser.
        nonce = request.session[REVIEW] = secrets.token_urlsafe()
        approval = signing.dumps([params, snapshot, nonce], salt=salt)
        form = ConsentForm(initial={"approval": approval}, offer=offer)
    callback = urlsplit(params["redirect_uri"])
    return render(
        request,
        "assistants/consent.html",
        {
            "page_title": TITLE,
            "assistant": client,
            "destination": callback.netloc,
            "local": callback.scheme == "http",
            "policy": policy,
            "offer": offer,
            "form": form,
            "not_confirming": not form.confirm_fields(),
        },
    )
