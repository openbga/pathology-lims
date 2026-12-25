"""allauth's second-factor step of a sign-in, as this deployment runs it (accounts.adapter
.ClosedSignupAdapter.get_login_stages puts it in place of allauth's own, under the same key)."""

from allauth.mfa.stages import AuthenticateStage


class SecondFactorStage(AuthenticateStage):
    """Asks for the account's authenticator as allauth's own step does, except after a sign-in
    through single sign-on where the deployment says the provider asks for a second factor
    itself (OIDC_SECOND_FACTOR_AT_PROVIDER, recorded with that step: accounts.single_sign_on)."""

    def _should_handle(self, request):
        from .models import SignInFactor
        from .signin_history import sign_in_factor

        user = self.login.user
        if (
            user is not None
            and sign_in_factor(request, user) == SignInFactor.SINGLE_SIGN_ON_PROVIDER
        ):
            return False
        return super()._should_handle(request)
