"""Whether an actionable page checked its required role on the reading it displays.

The supervisor keeps the same roles throughout. This records the application's checks on
ordinary GETs and correctable POSTs. An in-memory policy fixture also models a display-only
account on the last reading. No account memberships or case records are changed by the probe.
"""

import pytest

from accounts import roles as account_roles
from histology import microtomy_views, staining_views
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, reject

blocks = bench.blocks
slide = bench.slide
ready = bench.ready
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    "route", ["cut", "prepare", "cut-case", "reject", "cut-again", "send-back"]
)
def test_action_role_is_checked_for_the_account_read_with_each_actionable_form(
    client,
    supervisor,
    case,
    blocks,
    parts,
    slide,
    ready,
    he,
    route,
    monkeypatch,
):
    if route == "cut-again":
        reject(supervisor, case, slide, replace=True)
    if route == "cut-case":
        from histology.services import add_blocks

        add_blocks(
            actor=supervisor,
            case_id=case.pk,
            part_id=parts[0].pk,
            first_number=3,
            blocks=["Example new cassette"],
        )
    target = {
        "cut": [blocks[0].pk],
        "prepare": [parts[0].pk],
        "cut-case": [],
        "reject": [slide.pk],
        "cut-again": [slide.pk],
        "send-back": [],
    }[route]
    invalid, action = {
        "cut": ("count", "Record slides"),
        "prepare": ("count", "Record preparations"),
        "cut-case": ("kind", "Record slides"),
        "reject": ("reason", "Reject slide"),
        "cut-again": ("stain", "Record the slide"),
        "send-back": ("reason", "Send back to histology"),
    }[route]
    views = microtomy_views if route in {"cut", "prepare", "cut-case"} else staining_views
    name = "require_role" if route == "send-back" else "require_cutter"
    require = getattr(views, name)
    checked = []

    def observe(user, *roles):
        result = require(user, *roles)
        checked.append(user)
        return result

    monkeypatch.setattr(views, name, observe)
    client.force_login(supervisor)
    address = url(route, case.pk, *target)
    opened = client.get(address)
    assert button(opened, action)
    assert any(account is opened.wsgi_request.user for account in checked)
    data = rendered_inputs(opened.content.decode())
    checked.clear()
    page = client.post(address, {**data, invalid: ""})
    assert button(page, action) and page.context["form"].is_bound
    latest_checked = any(account is page.wsgi_request.user for account in checked)

    # Exercise the display policy using only this test's in-memory account model.
    # The form is invalid and there is no attempt to perform the underlying action.
    accounts = []
    actual_read = views.reading_account
    actual_roles = account_roles.effective_roles

    def remember_account(request):
        account = actual_read(request)
        accounts.append(account)
        return account

    def display_roles(account):
        if len(accounts) == 2 and account is accounts[-1]:
            return {"billing"}
        return actual_roles(account)

    monkeypatch.setattr(views, "reading_account", remember_account)
    monkeypatch.setattr(account_roles, "effective_roles", display_roles)
    limited = client.post(address, {**data, invalid: ""})
    assert len(accounts) == 2
    assert limited.status_code in (302, 403) or not button(limited, action), (
        "An action is offered for a case-reading-only role in the display fixture.",
        latest_checked,
    )
