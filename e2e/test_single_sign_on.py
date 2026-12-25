"""Single sign-on (accounts.single_sign_on) in the browser, against the local OpenID Connect
provider double (accounts/tests/oidc_provider.py): a staff member links their account on the
Single sign-on page (confirming it is them with their password, then an ordinary link to the
provider, because the site's form-action policy keeps form submissions on the site), signs out,
and signs in with "Sign in with <provider>"; the sign-in history names the way they signed in.
Run at desktop and phone widths in both themes. Without a provider configured nothing offers
single sign-on and its address answers as not found."""

import re

import pytest
from helpers import field, sign_in, sign_out
from playwright.sync_api import Page, expect

from accounts import single_sign_on as sso
from accounts.models import SingleSignOnLink, User
from accounts.tests.oidc_provider import CLIENT_ID, CLIENT_SECRET, Provider

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.confirmation]

STAFF = "demo_histotechnologist"
PROVIDER_NAME = "Example Identity"
SUBJECT = "248289761001"
LABEL = "pat.example"
ACCOUNT_BUTTON = re.compile(r"^(Demo |E2E |Account)")
PAGE_URL = re.compile(r"/account/single-sign-on/$")


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    """The provider double serves https with a certificate authority of its own, which the browser
    is not told about: its certificate errors are ignored (the application itself checks it)."""
    return {**browser_context_args, "ignore_https_errors": True}


@pytest.fixture
def provider(settings, monkeypatch, live_server):
    """A running provider whose page shows a Continue link (a person's step there), configured as
    the application's single sign-on provider; stopped and forgotten after the test. The
    application trusts the provider's own certificate authority, and its public address (from which
    the redirect address is built) is the test server's."""
    sso.reset()
    with Provider() as running:
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", running.ca_file)
        settings.PUBLIC_URL = live_server.url
        settings.SINGLE_SIGN_ON = True
        settings.OIDC_ISSUER = running.issuer
        settings.OIDC_CLIENT_ID = CLIENT_ID
        settings.OIDC_CLIENT_SECRET = CLIENT_SECRET
        settings.OIDC_PROVIDER_NAME = PROVIDER_NAME
        settings.OIDC_SCOPES = ["openid", "profile", "email"]
        settings.OIDC_TOKEN_AUTH_METHOD = "client_secret_basic"
        settings.OIDC_PROMPT = "login"
        settings.OIDC_ENDPOINT_HOSTS = []
        settings.OIDC_SECOND_FACTOR_AT_PROVIDER = False
        running.interactive = True
        running.next_subject = SUBJECT
        running.claims[SUBJECT] = {"preferred_username": LABEL}
        sso.reset()
        try:
            yield running
        finally:
            sso.reset()


def fits(page: Page, step: str) -> None:
    """The page does not scroll sideways and the browser logged no error."""
    overflow = page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 0, f"{step}: the page scrolls sideways by {overflow}px"
    assert page.console_errors == [], f"{step}: {page.console_errors}"


def tall_enough(view, control, step: str) -> None:
    """On a phone a primary control is a comfortable touch target."""
    if view.phone:
        assert control.bounding_box()["height"] >= 44, f"{step}: the control is under 44px tall"


def open_from_menu(page: Page, item: str) -> None:
    page.get_by_role("button", name=ACCOUNT_BUTTON).click()
    page.get_by_role("link", name=item, exact=True).click()


def at_provider(page: Page) -> None:
    """The person's step at the provider: its page, then Continue."""
    expect(page.get_by_role("heading", level=1, name="Example identity provider")).to_be_visible()
    page.get_by_role("link", name="Continue", exact=True).click()


def test_a_staff_member_links_their_account_and_signs_in_with_it(page: Page, demo, provider, view):
    name = User.objects.get(username=STAFF).get_full_name()
    sign_in(page, STAFF, demo.password)
    expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()

    # 1. Not linked yet.
    open_from_menu(page, "Single sign-on")
    expect(page).to_have_url(PAGE_URL)
    main = page.get_by_role("main")
    expect(page.get_by_role("heading", level=1, name="Single sign-on")).to_be_visible()
    status = main.get_by_role("region", name="Your link")
    expect(status).to_contain_text("Not linked")
    expect(status).to_contain_text(PROVIDER_NAME)
    fits(page, "not linked")

    # 2. The form opens in a dialog: confirm it is you, then the ordinary link to the provider.
    panel = main.get_by_role("region", name="Link your account")
    expect(panel).to_be_visible()
    opener = panel.get_by_role("button", name="Link your account", exact=True)
    tall_enough(view, opener, "open the link form")
    opener.click()
    dialog = page.get_by_role("dialog", name="Link your account")
    expect(dialog).to_be_visible()
    field(dialog, "Your password").fill(demo.password)
    link = dialog.get_by_role("button", name="Link your account", exact=True)
    tall_enough(view, link, "Link your account")
    fits(page, "link form")
    link.click()
    expect(page).to_have_url(re.compile(r"/account/single-sign-on/\?continue$"))
    expect(main.get_by_role("region", name=f"Continue to {PROVIDER_NAME}")).to_be_visible()
    go = main.get_by_role("link", name=f"Continue to {PROVIDER_NAME}", exact=True)
    tall_enough(view, go, "Continue to the provider")
    fits(page, "continue to provider")
    go.click()
    at_provider(page)

    expect(page).to_have_url(PAGE_URL)
    expect(
        page.get_by_text(f"Your account is linked to {LABEL} at {PROVIDER_NAME}")
    ).to_be_visible()
    status = page.get_by_role("main").get_by_role("region", name="Your link")
    expect(status).to_contain_text("Linked")
    expect(status).not_to_contain_text("Not linked")
    expect(status).to_contain_text(LABEL)
    fits(page, "linked")
    link_row = SingleSignOnLink.objects.get(user__username=STAFF)
    assert link_row.subject == SUBJECT and link_row.unlinked_at is None

    # 3. Sign out, then sign in with the provider.
    sign_out(page, who=ACCOUNT_BUTTON.pattern)
    button = page.get_by_role("link", name=f"Sign in with {PROVIDER_NAME}", exact=True)
    expect(button).to_be_visible()
    tall_enough(view, button, "Sign in with the provider")
    fits(page, "sign-in page")
    button.click()
    at_provider(page)

    expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()
    page.get_by_role("button", name=ACCOUNT_BUTTON).click()
    menu = page.locator(".dropdown-menu.show")
    expect(menu).to_contain_text(name)
    page.keyboard.press("Escape")
    fits(page, "dashboard")

    open_from_menu(page, "Sign-in history")
    expect(page.get_by_role("heading", level=1, name="Sign-in history")).to_be_visible()
    newest = page.get_by_role("table", name="Recent activity").locator("tbody tr").first
    expect(newest).to_contain_text("Signed in")
    expect(newest).to_contain_text("Single sign-on")
    fits(page, "sign-in history")


def test_without_a_provider_single_sign_on_is_not_offered(page: Page, demo):
    sso.reset()
    page.goto("/accounts/login/")
    expect(page.get_by_role("heading", level=1, name="Sign in")).to_be_visible()
    expect(page.get_by_text("Sign in with")).to_have_count(0)
    assert page.request.get("/account/single-sign-on/").status == 404

    sign_in(page, STAFF, demo.password, visit=False)
    expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()
    page.get_by_role("button", name=ACCOUNT_BUTTON).click()
    expect(page.get_by_role("link", name="Sign-in history")).to_be_visible()
    expect(page.get_by_role("link", name="Single sign-on")).to_have_count(0)
    response = page.goto("/account/single-sign-on/")
    assert response.status == 404
