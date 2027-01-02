"""Every page the demonstration leads to passes the automated accessibility check
(docs/accessibility.md), at both widths and in both themes.

The sweep opens each documented page once, as the first account that can. It starts from the pages
whose address needs no record and follows the links on them. Pages that need a state the
demonstration does not hold are in OTHER_STATES: the journeys that build those states check them
when run with --accessibility (conftest.py)."""

import re
from collections import Counter
from urllib.parse import urljoin, urlsplit

import pytest
from accessibility import documented_routes, route_of, violations
from conftest import View
from django.db import connection
from django.urls import NoReverseMatch, reverse
from helpers import sign_in
from playwright.sync_api import Page

from core.form_surfaces import FORM_SURFACES

pytestmark = pytest.mark.django_db(transaction=True)

# Which pages each account opens, by the start of the route's name, in this order: nobody signed in,
# an administrator, two roles with pages of their own, someone who records clinical results, then a
# client's portal account.
ACCOUNTS = {
    None: ("account",),
    "admin": ("",),
    "supervisor": ("access_review:", "archive:", "clinical:"),
    "pathologist": ("cases", "coding:", "cytology:", "further_work:", "reports:", "signout:"),
    "histotechnologist": ("clinical:",),
    "client": ("portal:",),
}
# How many records of one kind an account opens to find links to further pages.
RECORDS = 2
# ... and of a kind whose states lead to different pages: of the demonstration's portal orders, one
# has a case, one is closed and three wait for theirs, of which the oldest is late.
STATES = {"portal_orders:detail": 5}
# Forms opened for that many records too, where others are opened once: only the form of a returned
# result leads to its confirmation.
SEVERAL_STATES = {"clinical:result"}
# Pages that need a state the demonstration does not hold, checked by the journeys that build it.
OTHER_STATES = {
    "access_review:finding",
    "account-confirm-reveal",
    "account-new-password",
    "account-second-factor",
    "account-single-sign-on",
    "account_reset_password_from_key",
    "account_set_password",
    "admin:mfa_authenticator_delete",
    "archive:disposal",
    "archive:disposal-record",
    "archive:loan-return",
    "archive:remove",
    "assistants:authorize",
    "assistants:client-edit",
    "assistants:end",
    "cases-delayed",
    "cases:consultation-source",
    "catalog:gynecology-authority-grant",
    "consultation_returns:correct",
    "consultation_returns:inventory",
    "consultation_returns:review",
    "consultation_returns:select",
    "consultation_returns:void",
    "cytology:correlation-action",
    "cytology:correlation-review",
    "cytology:correlation-trigger",
    "cytology:gynecology-action",
    "cytology:gynecology-history",
    "emergency:start",
    "external_systems:identifier-remove",
    "external_systems:image-remove",
    "further_work:abandon",
    "further_work:check",
    "further_work:end",
    "further_work:invalidate",
    "further_work:scan",
    "further_work:stain",
    "further_work:start",
    "histology:gynecology-slide",
    "histology:scan",
    "intraoperative:correct",
    "intraoperative:correlate",
    "intraoperative:result",
    "intraoperative:void",
    "mfa_activate_totp",
    "mfa_authenticate",
    "mfa_view_recovery_codes",
    "outages:receipt-accession",
    "outages:reopen",
    "outbound:message",
    "outbound:resend",
    "quality-records",
    "referrals:dispatch-cancel",
    "referrals:dispatch-detail",
    "referrals:dispatch-return",
    "referrals:dispatch-stop",
    "referrals:source-history",
    "referrals:source-review",
    "referrals:source-upload",
    "referrals:source-withdraw",
    "reportable:entry",
    "reportable:not-reportable",
    "reportable:reported",
    "reportable:return",
    "reports:add_addendum",
    "reports:amend",
    "reports:amendment_contacts",
    "reports:call_correct",
    "reports:call_void",
    "reports:contact_correct",
    "reports:contact_record",
    "reports:contact_void",
    "reports:copy_withdraw",
    "reports:delivery",
    "reports:delivery_record",
    "reports:delivery_void",
    "reports:gynecology-sign",
    "reports:version",
    "requisitions:authorization-withdraw",
    "requisitions:authorize",
    "requisitions:contact",
    "requisitions:decide",
    "requisitions:solicit",
    "retention:hold-release",
    "signout:diagnosis-edit",
    "signout:marker-completion",
    "signout:previous-relation",
    "signout:review-ask",
    "signout:review-close",
    "signout:review-reply",
    "stain_runs:abandon",
    "stain_runs:end",
}
# Pages no journey checks either, named in docs/accessibility.md.
NOT_CHECKED = {
    "account_confirm_email",
    "account_confirm_login_code",
    "admin:accounts_user_single_sign_on",
    "admin:logout",
    "admin:mfa_authenticator_change",
    "admin:mfa_authenticator_history",
    "announcement-edit",
    "archive:disposal-cancel",
    "cases:consultation-correct-receipt",
    "cases:consultation-correct-source",
    "cases:consultation-receipt",
    "cases:consultation-reveal-receipt",
    "histology:checked",
    "histology:ready-again",
    "histology:stained",
    "mfa_deactivate_totp",
    "mfa_generate_recovery_codes",
    "mfa_reauthenticate",
    "referrals:dispatch-correct",
    "referrals:dispatch-void",
}
LINK = re.compile(r'href="([^"#?]+)')


def documented_pages() -> dict[str, str | None]:
    """Each page with operator help, and its address when that needs no record."""
    pages = {}
    for route in sorted(documented_routes()):
        try:
            pages[route] = reverse(route)
        except NoReverseMatch:
            pages[route] = None
    return pages


def sweep(page: Page, pages: dict, left: set, found: list, routes: tuple) -> None:
    def opens(route):
        return route in pages and route.startswith(routes)

    waiting = {address: route for route, address in pages.items() if address and opens(route)}
    opened, visits = set(waiting), Counter()
    while waiting and any(map(opens, left)):
        address = min(waiting, key=lambda candidate: visits[waiting[candidate]])
        route = waiting.pop(address)
        once = route in FORM_SURFACES.keys() - SEVERAL_STATES
        if visits[route] == (1 if once else STATES.get(route, RECORDS)):
            continue
        visits[route] += 1
        if route in left:
            response = page.goto(address)
            if response.status == 200 and route_of(page.url) == route:
                left.discard(route)
                found += [f"{address}: {problem}" for problem in violations(page)]
        else:
            response = page.request.get(address)
            excepted = route in OTHER_STATES | NOT_CHECKED
            if excepted and response.ok and route_of(response.url) == route:
                found.append(f"{address}: the demonstration opens {route}: check it here.")
        for link in LINK.findall(response.text()):
            link = urlsplit(urljoin(address, link)).path
            if link not in opened:
                opened.add(link)
                if opens(reached := route_of(link)):
                    waiting[link] = reached


def test_every_page_of_the_demonstration_passes(page: Page, demo, view: View):
    from accounts.models import User

    # PostgreSQL plans the access lists badly until it has seen how much the seed loaded.
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE")
    # The account console opens for a site owner.
    User.objects.filter(username="demo_admin").update(is_staff=True, is_superuser=True)
    pages = documented_pages()
    elsewhere = OTHER_STATES | NOT_CHECKED
    assert not elsewhere - pages.keys(), "Remove pages that no longer exist."
    left, found = pages.keys() - elsewhere, []
    for account, routes in ACCOUNTS.items():
        page.context.clear_cookies()
        if account:
            sign_in(page, f"demo_{account}", demo.password)
            page.wait_for_url(lambda url: "/accounts/login/" not in url)
        sweep(page, pages, left, found, routes)
    page.goto("/no-such-page/")
    found += [f"Error page: {problem}" for problem in violations(page)]
    assert not found, "\n".join(found)
    assert not left, f"The demonstration no longer leads to these pages: {sorted(left)}"
