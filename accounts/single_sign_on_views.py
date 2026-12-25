"""Single sign-on's pages (accounts.single_sign_on): leaving for the provider to sign in, the
provider's answer, and the owner's Single sign-on page. Each answers as not found until the
deployment configures single sign-on.

The sign-in button is an ordinary link: the site's form-action policy ('self') also governs the
redirects that follow a form's submission, so a form never sends the browser to the provider. For
the same reason linking is two steps: the owner confirms it is them on the page (a form), and the
page then offers an ordinary link to the provider, which works once, in this browser, for
PENDING_SECONDS.

Until the deployment configures single sign-on, the owner's page, the start and the provider's
answer are routes the resolver does not match (configured_path), so their addresses answer as not
found for every audience and method, before any other rule (signing in, the CSRF check, a shared
account's or a held session's own pages); the admin console's page answers as not found before the
admin console's own sign-in and CSRF check (admin_configured_only).

The redirect address registered at the provider is fixed: the deployment's public address
(jobs.outbox.base_url: PUBLIC_URL, as for links in emailed notices), whichever of the
deployment's host names the browser used.
"""

import functools

from allauth.account.internal.flows.login import perform_login, record_authentication
from allauth.account.models import Login
from allauth.core import ratelimit
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.urls.resolvers import URLPattern
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods

from . import single_sign_on as sso
from .confirmation import ConfirmIdentity

PAGE = "account-single-sign-on"


def _configured():
    if not sso.configured():
        raise Http404("Single sign-on is not configured.")


def configured_only(view):
    """Answer as not found until the deployment configures single sign-on (inside the route
    configured_path gives, as a second check)."""

    @functools.wraps(view)
    def wrapped(request, *args, **kwargs):
        _configured()
        return view(request, *args, **kwargs)

    return wrapped


def admin_configured_only(view):
    """For the admin console's page (accounts.admin): not found until the deployment configures
    single sign-on, before the admin console's own sign-in and CSRF check. The view inside checks
    CSRF itself (AdminSite.admin_view), so the middleware's check, which would answer first, is left
    to it."""
    wrapped = configured_only(view)
    wrapped.csrf_exempt = True
    return wrapped


class ConfiguredPattern(URLPattern):
    """A route that the resolver matches only while the deployment configures single sign-on;
    reversing it works either way."""

    def resolve(self, path):
        if not sso.configured():
            return None
        return super().resolve(path)


def configured_path(route, view, name):
    pattern = path(route, view, name=name)
    pattern.__class__ = ConfiguredPattern
    return pattern


def _callback_uri():
    """The fixed redirect address: the deployment's public address and the callback's path."""
    from jobs.outbox import base_url

    return base_url() + reverse("account-sso-callback")


def _safe_next(request, value):
    """A page of this site to go to after signing in, or None: a path on this host only."""
    if not isinstance(value, str) or not value.startswith("/") or value.startswith("//"):
        return None
    if "\\" in value or any(not ch.isprintable() for ch in value):
        return None
    if not url_has_allowed_host_and_scheme(
        value, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return None
    return value


def _session_id(request):
    state = getattr(request, "account_session", None)
    return state.id if state is not None else None


@configured_only
@never_cache
@require_GET
def sign_in_start(request):
    """Leave for the provider to sign in (the sign-in page's button). Opening it only starts a
    request: the answer must come back to this browser's session with the state it was given,
    within PENDING_SECONDS, and is used once."""
    next_url = _safe_next(request, request.GET.get("next"))
    if request.user.is_authenticated:
        return redirect(next_url or settings.LOGIN_REDIRECT_URL)
    # A new sign-in abandons any other under way in this browser.
    sso.discard_sign_in(request)
    # The request limit of the sign-in form, by address: each start asks the provider.
    if not ratelimit.consume(request, action="login"):
        messages.error(request, "Too many sign-in attempts. Wait a minute, then try again.")
        return redirect(settings.LOGIN_URL)
    try:
        url, pending = sso.begin(sso.SIGN_IN, _callback_uri(), next=next_url)
    except sso.ProviderUnavailable as unavailable:
        sso.log_unavailable(request, unavailable.step)
        messages.error(request, sso.UNAVAILABLE)
        return redirect(settings.LOGIN_URL)
    request.session[sso.PENDING_KEY] = pending
    return redirect(url)


@configured_only
@never_cache
@require_GET
@sensitive_variables()
def callback(request):
    """Where the provider sends the browser back, for a sign-in or a link. The answer is claimed
    once (single_sign_on.claim_outcome), so two requests carrying it at the same moment, even from
    one browser session, go on once; the other is refused as already used."""
    pending = request.session.pop(sso.PENDING_KEY, None)  # each request is answered once
    purpose = pending.get("purpose") if isinstance(pending, dict) else None
    linking = purpose == sso.LINK
    back = PAGE if linking and request.user.is_authenticated else settings.LOGIN_URL
    if not sso.answered(pending, request.GET):
        sso.log_refusal(None, request, "state")
        return _refuse(request, sso.EXPIRED, back)
    claimed = sso.claim_outcome(pending)
    if claimed == sso.TAKEN:
        # Another request carrying this answer took it: that request decides for the browser,
        # whose session this one leaves as it is.
        sso.log_refusal(None, request, "used")
        request.session.modified = False
        messages.error(request, sso.EXPIRED)
        return redirect(back)
    if claimed != sso.CLAIMED:
        # The shared cache could not be used: nobody holds the answer, which is refused like any
        # other, with nothing left to resume.
        sso.log_unavailable(request, "claim")
        return _refuse(request, sso.UNAVAILABLE, back)
    try:
        found = sso.identity(pending, request.GET)
    except sso.ProviderUnavailable as unavailable:
        sso.log_unavailable(request, unavailable.step)
        return _refuse(request, sso.UNAVAILABLE, back)
    except sso.Refused as refused:
        sso.log_refusal(None, request, refused.reason)
        return _refuse(request, refused.message, back)
    if linking:
        return _linked(request, pending, found)
    return _sign_in(request, pending, found)


def _refuse(request, message, back):
    """A refused answer: in a browser not signed in, every sign-in under way there is discarded."""
    if not request.user.is_authenticated:
        sso.discard_sign_in(request)
    messages.error(request, message)
    return redirect(back)


def _linked(request, pending, found):
    if not request.user.is_authenticated:
        messages.error(request, sso.NOT_YOURS)
        return redirect(settings.LOGIN_URL)
    try:
        sso.link(actor=request.user, pending=pending, found=found, session_id=_session_id(request))
    except PermissionDenied as refused:
        messages.error(request, str(refused) or sso.NOT_YOURS)
        return redirect(PAGE)
    except ValidationError as refused:
        messages.error(request, " ".join(refused.messages))
        return redirect(PAGE)
    messages.success(
        request,
        f"Your account is linked to {found.label} at {sso.provider_name()}. You can now sign in "
        "with it.",
    )
    return redirect(PAGE)


def _sign_in(request, pending, found):
    next_url = _safe_next(request, pending.get("next"))
    if request.user.is_authenticated:
        # Signed in meanwhile, in another tab: this answer signs in nobody else.
        messages.info(request, "You are already signed in.")
        return redirect(next_url or settings.LOGIN_REDIRECT_URL)
    user, link_id = sso.account_for(found, request)
    if user is None:
        return _refuse(request, sso.NOT_SIGNED_IN, settings.LOGIN_URL)
    # The provider's sign-in as the first step of allauth's own sign-in, as a password is: the
    # account's second factor, the deactivation and system account checks (accounts.adapter), the
    # session and its rules (accounts.sessions) follow from there. The record holds the link's id
    # and whether the provider stands for the second factor: never a claim.
    record_authentication(
        request,
        user,
        method=sso.METHOD,
        link=link_id,
        provider_second_factor=True if settings.OIDC_SECOND_FACTOR_AT_PROVIDER else None,
    )
    return perform_login(request, Login(user=user, redirect_url=next_url))


LINK = "link"
UNLINK = "unlink"


def redraw_for(form, link):
    """A refused unlink form, drawn again to end `link` (the link the page now shows), keeping
    everything else that was typed."""
    data = form.data.copy()
    data["drawn"] = str(link.pk)
    form.data = data


class LinkForm(ConfirmIdentity, forms.Form):
    """Confirm it is you before leaving for the provider to link the account."""


class UnlinkForm(ConfirmIdentity, forms.Form):
    """Confirm it is you before ending the account's link. `drawn` is the link the page showed."""

    drawn = forms.IntegerField(widget=forms.HiddenInput, min_value=1)


def _pending_link(request, user):
    """The link request under way for this account and session, with its provider address, or
    None (used, expired, another account's or another session's)."""
    pending = request.session.get(sso.PENDING_KEY)
    if not isinstance(pending, dict) or pending.get("purpose") != sso.LINK:
        return None
    if pending.get("user") != user.pk or pending.get("session") != str(_session_id(request)):
        return None
    try:
        started = float(pending.get("started"))
    except TypeError, ValueError:
        return None
    if not 0 <= timezone.now().timestamp() - started <= sso.PENDING_SECONDS:
        return None
    url = pending.get("url")
    return url if isinstance(url, str) and sso.endpoint_allowed(url) else None


@configured_only
@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters()
def single_sign_on_page(request):
    """The owner's Single sign-on page: the account's link, and linking or unlinking it. A POST
    that carries the link it showed (`drawn`) is an unlink, any other a link: a page drawn before
    the link changed never turns one into the other."""
    user = request.user
    refused = sso.link_refusal(user)
    if refused == sso.STAFF_ONLY:
        raise PermissionDenied(refused)
    link = sso.current_link(user)
    context = {
        "page_title": "Single sign-on",
        "provider": sso.provider_name(),
        "link": link,
        "link_signs_in": sso.signs_in(link),
        "second_factor_at_provider": settings.OIDC_SECOND_FACTOR_AT_PROVIDER,
        "pending_minutes": sso.PENDING_SECONDS // 60,
        "shared": refused == sso.SHARED,
    }
    if refused:
        # A shared demonstration account: shown, never changed.
        if request.method == "POST":
            raise PermissionDenied(refused)
        return render(request, "accounts/single_sign_on.html", context)
    from .confirmation import read

    intent = None
    if request.method == "POST":
        intent = UNLINK if "drawn" in request.POST else LINK
        if intent == UNLINK:
            # Unlink also cancels a link request this browser started in another tab.
            request.session.pop(sso.PENDING_KEY, None)
    local = read(user)
    if not (local.password or local.app):
        # Nothing here can confirm it is them (accounts.confirmation): no form, and the way out.
        context["no_local_factor"] = sso.NO_LOCAL_FACTOR
        return render(request, "accounts/single_sign_on.html", context)
    continue_url = _pending_link(request, user) if link is None else None
    if request.method == "GET" and continue_url and "continue" in request.GET:
        context["continue_url"] = continue_url
        return render(request, "accounts/single_sign_on.html", context)
    if link is None and intent == UNLINK:
        # The link the page showed was ended meanwhile.
        context["stale"] = sso.UNLINK_ENDED
        context["form"] = LinkForm()
        return render(request, "accounts/single_sign_on.html", context)
    if link is not None and intent == LINK:
        context["stale"] = sso.ALREADY_LINKED
        context["form"] = UnlinkForm(initial={"drawn": link.pk})
        return render(request, "accounts/single_sign_on.html", context)
    if link is None:
        form = LinkForm(request.POST if intent == LINK else None)
        if intent == LINK and form.is_valid():
            try:
                kept = sso.start_link(actor=user, session_id=_session_id(request))
                url, pending = sso.begin(sso.LINK, _callback_uri(), **kept)
            except sso.ProviderUnavailable as unavailable:
                sso.log_unavailable(request, unavailable.step)
                form.add_error(None, sso.UNAVAILABLE)
            except PermissionDenied as error:
                form.add_error(None, str(error))
            except ValidationError as error:
                form.add_error(None, error)
            else:
                request.session[sso.PENDING_KEY] = {**pending, "url": url}
                return redirect(reverse(PAGE) + "?continue")
    else:
        form = UnlinkForm(request.POST if intent == UNLINK else None, initial={"drawn": link.pk})
        if intent == UNLINK and form.is_valid():
            try:
                sso.unlink_own(actor=user, drawn=form.cleaned_data["drawn"])
            except PermissionDenied as error:
                form.add_error(None, str(error))
            except ValidationError as error:
                form.add_error(None, error)
                # Drawn again for the link as it is now, so that the form unlinks the link shown.
                link = sso.current_link(user)
                context.update(link=link, link_signs_in=sso.signs_in(link))
                if link is None:
                    context["form"] = LinkForm()
                    context["stale"] = sso.UNLINK_ENDED
                    return render(request, "accounts/single_sign_on.html", context)
                redraw_for(form, link)
            else:
                messages.success(
                    request,
                    f"Your account is no longer linked: {sso.provider_name()} no longer signs you "
                    "in. Sign in with your password.",
                )
                return redirect(PAGE)
    context["form"] = form
    return render(request, "accounts/single_sign_on.html", context)
