"""Who may change an account's sign-in settings from the session they are using.

Shared demonstration accounts keep the credentials their deployment published.
`seed_demo --announce-accounts` publishes one password for several accounts and marks them
`credentials_locked`. Anyone can sign in to them, so nobody may change the password, the email
addresses or the two-factor settings and lock the next visitor out. For such an account every
account-settings page is refused except signing in and out; the user menu hides the links too.

A session that single sign-on started (accounts.single_sign_on) proved the person at the
laboratory's provider, not here. From such a session, the pages that set the account's own sign-in
factors (FACTOR_ROUTES: setting a password, the email addresses a password reset or a sign-in code
is sent to, adding or removing an authenticator app, recovery codes) need a fresh local proof
first: the account's password, or a code from its authenticator app, given on the re-authentication
page within the last ACCOUNT_REAUTHENTICATION_TIMEOUT seconds. A password marked as compromised is
not that proof: only a code is then. An account with neither cannot change them from that session:
it is told to ask the laboratory's administrator for a password reset. Changing the password asks
for the current one on its own form, and linking or unlinking asks Confirm it is you
(accounts.confirmation), so both need that proof already. Choose a new password, after a superuser
marked the password as compromised (accounts.compromised), is not one of these pages: the marked
password cannot be the proof.
"""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect

ALLOWED_ROUTES = frozenset({"account_login", "account_logout"})
REFUSAL = (
    "This is a shared demonstration account. Its password, email addresses and two-factor "
    "settings cannot be changed."
)
# The admin console's single sign-on page (accounts.admin): while single sign-on is not configured
# it answers as not found here, before the holds that follow (accounts.enrolment,
# accounts.compromised) would send a held session elsewhere. (The person's own single sign-on
# routes are not even matched then: accounts.single_sign_on_views.configured_path.)
SINGLE_SIGN_ON_ADMIN_ROUTES = frozenset({"admin:accounts_user_single_sign_on"})
FACTOR_ROUTES = frozenset(
    {
        "account_set_password",
        "account_email",
        "mfa_activate_totp",
        "mfa_deactivate_totp",
        "mfa_generate_recovery_codes",
        "mfa_view_recovery_codes",
        "mfa_download_recovery_codes",
    }
)
NO_LOCAL_PROOF = (
    "You signed in through single sign-on, and your account has no password or authenticator app "
    "to confirm it is you here, so its sign-in settings cannot be changed from this session. Ask "
    "your laboratory's administrator to reset your password."
)
MARKED_PASSWORD = (
    "You signed in through single sign-on. Your password was marked as compromised, so it cannot "
    "confirm it is you, and your account has no authenticator app to confirm it instead. Ask your "
    "laboratory's administrator to reset your password."
)


def started_by_single_sign_on(request):
    """Whether the session this request is signed in through started with single sign-on (its
    factor, as accounts.sessions.start_session recorded it)."""
    from .models import AccountSession
    from .single_sign_on import FACTORS

    state = getattr(request, "account_session", None)
    if state is None:
        return False
    factor = (
        AccountSession.objects.filter(pk=state.id, user_id=request.user.pk)
        .values_list("factor", flat=True)
        .first()
    )
    return factor in FACTORS


def needs_local_proof(request):
    """For a page of FACTOR_ROUTES: None when it may go on, else the answer (a refusal, or the
    re-authentication page that returns to it)."""
    from allauth.account.adapter import get_adapter
    from allauth.account.internal.flows.reauthentication import (
        did_recently_reauthenticate,
        get_reauthentication_flows,
        suspend_request,
    )

    from .compromised import is_marked, provider_session_proof

    if not started_by_single_sign_on(request):
        return None
    user = request.user
    if is_marked(user.pk):
        # Someone else may know the password: only a code from an authenticator the account already
        # has counts, as on Choose a new password.
        answer, unproved = provider_session_proof(request, user)
        if unproved:
            messages.error(request, MARKED_PASSWORD)
            return redirect("dashboard")
        return answer
    if not get_reauthentication_flows(user):
        messages.error(request, NO_LOCAL_PROOF)
        return redirect("dashboard")
    if did_recently_reauthenticate(request):
        return None
    methods = get_adapter(request).get_reauthentication_methods(user)
    return suspend_request(request, methods[0]["url"])


class LockedCredentialsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        if match.view_name in SINGLE_SIGN_ON_ADMIN_ROUTES:
            from .single_sign_on import configured

            if not configured():
                raise Http404("Single sign-on is not configured.")
        settings_page = match.route.startswith("accounts/") or match.view_name.startswith(
            "admin:password_change"
        )
        if not settings_page or match.view_name in ALLOWED_ROUTES:
            return None  # decided from the route alone, without loading the session
        user = request.user
        if not user.is_authenticated:
            return None
        if user.credentials_locked:
            messages.warning(request, REFUSAL)
            return redirect("dashboard")
        if match.view_name in FACTOR_ROUTES:
            return needs_local_proof(request)
        return None
