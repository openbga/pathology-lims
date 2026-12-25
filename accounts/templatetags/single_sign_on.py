"""Whether the sign-in page and the account menu offer single sign-on (accounts.single_sign_on)."""

from django import template

register = template.Library()


@register.simple_tag
def single_sign_on_provider():
    """The provider's name while the deployment configures single sign-on, else ""."""
    from accounts import single_sign_on

    return single_sign_on.provider_name() if single_sign_on.configured() else ""


@register.simple_tag
def single_sign_on_start_url(next_page=None):
    """Where the sign-in page's Sign in with button goes, keeping the page to return to; "" while
    single sign-on is not configured."""
    from django.urls import reverse
    from django.utils.http import urlencode

    from accounts import single_sign_on

    if not single_sign_on.configured():
        return ""
    url = reverse("account-sso-start")
    if isinstance(next_page, str) and next_page:
        url += "?" + urlencode({"next": next_page})
    return url
