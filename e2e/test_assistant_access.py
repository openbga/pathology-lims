"""Assistant access in Chromium: the administrator's switch and a registration, a staff member
approving a synthetic assistant and ending the connection, and an administrator ending one with a
reason. The assistant returns to the live server's own health address, so nothing leaves it."""

import re
from datetime import timedelta
from urllib.parse import urlencode, urlsplit

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field
from playwright.sync_api import Page, expect

from accounts.models import User
from assistants import registry
from assistants.models import Activity, Client, Connection, Policy

pytestmark = pytest.mark.django_db(transaction=True)

CLIENT_ID = "example-reader"


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def notes_sit_under_their_values(page):
    """A note under a cell's value keeps the value's width, including in a phone's stacked rows,
    instead of becoming a narrow column of its own beside the value."""
    assert page.evaluate(
        """() => [...document.querySelectorAll("main td .vr-sub")].every((note) => {
          const cell = note.closest("td").getBoundingClientRect();
          return note.getBoundingClientRect().width >= cell.width / 2;
        })"""
    )


@pytest.mark.confirmation
def test_switch_on_and_register_an_assistant(page: Page, demo, sign_in_as, view):
    sign_in_as("admin")
    page.goto(reverse("assistants:settings"))
    main = page.get_by_role("main")
    expect(main).to_contain_text("Assistant access is off")
    expect(main).to_contain_text("No registered assistants")
    expect(main).to_contain_text("See whose account this is")
    lookups = main.get_by_role("table", name="What a connection can read")
    stains = lookups.get_by_role("row").filter(has_text="List stains")
    expect(stains).to_contain_text("Laboratory set-up: Code, Name, Kind of stain, Needs a control")
    fits(page)

    page.get_by_role("link", name="Edit assistant access", exact=True).click()
    form = page.get_by_role("main")
    field(form, "Switch on assistant access").check()
    field(form, "Laboratory supervisor").check()
    field(form, "End after days without use").fill("31")
    field(form, "Reason").fill("Pilot with the supervisors")
    field(form, "Your password").fill(demo.password)
    form.get_by_role("button", name="Save changes").click()
    # Refused: the limit is 1 to 30. What was typed stays.
    expect(field(form, "Reason")).to_have_value("Pilot with the supervisors")
    field(form, "End after days without use").fill("5")
    if field(form, "Your password").count():
        field(form, "Your password").fill(demo.password)
    form.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Assistant access saved.")).to_be_visible()
    expect(main).to_contain_text("No one can connect")
    policy = Policy.objects.get()
    assert policy.is_enabled and policy.roles == ["supervisor"] and policy.idle_days == 5

    main.get_by_role("link", name="Add assistant").click()
    add = page.get_by_role("main")
    field(add, "Assistant name").fill("Example reader")
    field(add, "Client ID").fill(CLIENT_ID)
    field(add, "Return addresses").fill("https://assistant.example/return")
    field(add, "Reason").fill("Approved reader")
    if field(add, "Your password").count():
        field(add, "Your password").fill(demo.password)
    add.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Assistant access saved.")).to_be_visible()
    expect(main.get_by_role("link", name="Example reader")).to_be_visible()
    expect(main).not_to_contain_text("No one can connect")
    expect(main).to_contain_text("Assistant registered")
    assert Client.objects.get().is_active
    fits(page)


@pytest.mark.confirmation
def test_approve_and_end_a_connection(page, demo, sign_in_as, settings, live_server, view):
    settings.PUBLIC_URL = "https://lab.example"
    settings.ASSISTANT_DEMO_CLIENTS = (CLIENT_ID,)
    settings.CSRF_TRUSTED_ORIGINS = [live_server.url]
    sign_in_as("supervisor")
    user = User.objects.get(username="demo_supervisor")
    Policy.objects.create(changed_by=user, is_enabled=True, roles=["supervisor"])
    callback = live_server.url.replace("localhost", "127.0.0.1") + reverse("health")
    Client.objects.create(
        client_id=CLIENT_ID, name="Example reader", redirect_uris=[callback], changed_by=user
    )
    # Stand in for the deployment's HTTPS proxy, on the local application only.
    page.route(
        "**/oauth/authorize*",
        lambda route: route.continue_(
            headers={**route.request.headers, "X-Forwarded-Proto": "https"}
        ),
    )
    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": callback,
        "resource": settings.PUBLIC_URL + "/mcp",
        "response_type": "code",
        "code_challenge_method": "S256",
        "code_challenge": "b" * 43,
        "state": "synthetic-state",
    }
    page.goto(reverse("assistants:authorize") + "?" + urlencode(params))
    main = page.get_by_role("main")
    expect(main.get_by_text("Example reader", exact=True)).to_be_visible()
    expect(main.get_by_text(urlsplit(callback).netloc, exact=True)).to_be_visible()
    expect(main).to_contain_text("Return to this computer")
    expect(main).to_contain_text("It cannot read cases or patients")
    expect(main.get_by_text("List client organizations", exact=True)).to_be_visible()
    fits(page)
    field(page, "Your password").fill(demo.password)
    page.get_by_role("button", name="Approve connection").click()
    expect(page).to_have_url(re.compile(re.escape(callback) + r"\?code=.+state=synthetic-state"))
    row = Connection.objects.get(user=user)
    assert row.tools == list(registry.BASE_TOOLS) and row.ended_at is None
    assert row.case_work is False
    assert Activity.objects.filter(action="approval", connection=row).exists()

    page.goto(reverse("assistants:connections"))
    fits(page)
    page.get_by_role("button", name=re.compile("End connection to Example reader")).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name=re.compile("End connection")).click()
    expect(page.get_by_text("Ended the connection to Example reader.")).to_be_visible()
    row.refresh_from_db()
    assert row.ended_by == user and row.ended_at is not None


@pytest.mark.confirmation
def test_allow_case_work_and_approve_it_for_one_connection(
    page, demo, sign_in_as, settings, live_server, view
):
    settings.PUBLIC_URL = "https://lab.example"
    settings.ASSISTANT_DEMO_CLIENTS = (CLIENT_ID,)
    settings.CSRF_TRUSTED_ORIGINS = [live_server.url]
    admin = User.objects.get(username="demo_admin")
    Policy.objects.create(changed_by=admin, is_enabled=True, roles=["supervisor", "admin"])
    callback = live_server.url.replace("localhost", "127.0.0.1") + reverse("health")
    registration = Client.objects.create(
        client_id=CLIENT_ID, name="Example reader", redirect_uris=[callback], changed_by=admin
    )

    sign_in_as("admin")
    page.goto(reverse("assistants:client-edit", args=[registration.pk]))
    form = page.get_by_role("main")
    field(form, "Allow case work").check()
    field(form, "Reason").fill("Pilot of case look-ups")
    if field(form, "Your password").count():
        field(form, "Your password").fill(demo.password)
    form.get_by_role("button", name="Save changes").click()
    # Refused without the agreement statement. What was typed stays.
    expect(form).to_contain_text("Record the written agreement before switching case work on.")
    expect(field(form, "Reason")).to_have_value("Pilot of case look-ups")
    field(form, "Agreement statement").fill("Agreement EX-01 with Example Assistant Services.")
    if field(form, "Your password").count():
        field(form, "Your password").fill(demo.password)
    form.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Assistant access saved.")).to_be_visible()
    main = page.get_by_role("main")
    expect(main.get_by_role("table", name="Registered assistants")).to_contain_text(
        "Agreement recorded by"
    )
    expect(main).to_contain_text("through Example reader.")
    fits(page)
    notes_sit_under_their_values(page)

    page.route(
        "**/oauth/authorize*",
        lambda route: route.continue_(
            headers={**route.request.headers, "X-Forwarded-Proto": "https"}
        ),
    )
    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": callback,
        "resource": settings.PUBLIC_URL + "/mcp",
        "response_type": "code",
        "code_challenge_method": "S256",
        "code_challenge": "b" * 43,
        "state": "synthetic-state",
    }
    page.goto(reverse("assistants:authorize") + "?" + urlencode(params))
    main = page.get_by_role("main")
    expect(main).to_contain_text("Your laboratory allows case work for this assistant.")
    notice = main.get_by_role("status").filter(has_text="allows case work")
    expect(notice.get_by_role("listitem")).to_contain_text(
        [
            registry.TOOLS[name].title
            for name in registry.CASE_TOOLS
            if registry.TOOLS[name].usable_by(admin)
        ]
    )
    # The demonstration administrator holds no Pathologist role: no worklist is offered.
    assert not registry.TOOLS["read_worklist"].usable_by(admin)
    expect(notice).not_to_contain_text("Read your worklist")
    choice = field(main, "Also allow case work for this connection")
    expect(choice).not_to_be_checked()
    fits(page)
    choice.check()
    if field(page, "Your password").count():
        field(page, "Your password").fill(demo.password)
    page.get_by_role("button", name="Approve connection").click()
    expect(page).to_have_url(re.compile(re.escape(callback) + r"\?code=.+state=synthetic-state"))
    row = Connection.objects.get(user=admin)
    assert row.case_work is True
    # The worklist is offered only to an account holding the Pathologist role itself.
    usable = [name for name in registry.CASE_TOOLS if registry.TOOLS[name].usable_by(admin)]
    assert row.tools == [*registry.BASE_TOOLS, *usable]


@pytest.mark.confirmation
def test_allow_clinical_text_and_approve_it_with_case_work(
    page, demo, sign_in_as, settings, live_server, view
):
    settings.PUBLIC_URL = "https://lab.example"
    settings.ASSISTANT_DEMO_CLIENTS = (CLIENT_ID,)
    settings.CSRF_TRUSTED_ORIGINS = [live_server.url]
    admin = User.objects.get(username="demo_admin")
    Policy.objects.create(changed_by=admin, is_enabled=True, roles=["supervisor", "admin"])
    callback = live_server.url.replace("localhost", "127.0.0.1") + reverse("health")
    registration = Client.objects.create(
        client_id=CLIENT_ID,
        name="Example reader",
        redirect_uris=[callback],
        changed_by=admin,
        agreement="Agreement EX-01 with Example Assistant Services.",
        agreed_by=admin,
        agreed_at=timezone.now(),
        case_work=True,
    )

    sign_in_as("admin")
    page.goto(reverse("assistants:client-edit", args=[registration.pk]))
    form = page.get_by_role("main")
    field(form, "Allow clinical text").check()
    field(form, "Reason").fill("Pilot of clinical text")
    if field(form, "Your password").count():
        field(form, "Your password").fill(demo.password)
    form.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Assistant access saved.")).to_be_visible()
    main = page.get_by_role("main")
    expect(main.get_by_role("table", name="Registered assistants")).to_contain_text(
        "With clinical text"
    )
    expect(main).to_contain_text(
        "Clinical text: only connections a person approved for it with case work, through "
        "Example reader."
    )
    fits(page)
    notes_sit_under_their_values(page)

    page.route(
        "**/oauth/authorize*",
        lambda route: route.continue_(
            headers={**route.request.headers, "X-Forwarded-Proto": "https"}
        ),
    )
    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": callback,
        "resource": settings.PUBLIC_URL + "/mcp",
        "response_type": "code",
        "code_challenge_method": "S256",
        "code_challenge": "b" * 43,
        "state": "synthetic-state",
    }
    page.goto(reverse("assistants:authorize") + "?" + urlencode(params))
    main = page.get_by_role("main")
    notice = main.get_by_role("status").filter(has_text="allows case work")
    expect(notice).to_contain_text("It also allows clinical text.")
    expect(notice).to_contain_text("Read a case's clinical text")
    text = field(main, "Also allow clinical text for this connection")
    expect(text).not_to_be_checked()
    fits(page)
    # Clinical text alone keeps the page, with the choice and a message.
    text.check()
    if field(page, "Your password").count():
        field(page, "Your password").fill(demo.password)
    page.get_by_role("button", name="Approve connection").click()
    expect(main).to_contain_text("Also allow case work to allow clinical text.")
    expect(field(main, "Also allow clinical text for this connection")).to_be_checked()
    assert not Connection.objects.filter(user=admin).exists()
    field(main, "Also allow case work for this connection").check()
    if field(page, "Your password").count():
        field(page, "Your password").fill(demo.password)
    page.get_by_role("button", name="Approve connection").click()
    expect(page).to_have_url(re.compile(re.escape(callback) + r"\?code=.+state=synthetic-state"))
    row = Connection.objects.get(user=admin)
    assert row.case_work is True and row.clinical_text is True
    usable = [name for name in registry.CASE_TOOLS if registry.TOOLS[name].usable_by(admin)]
    assert row.tools == [*registry.BASE_TOOLS, *usable, *registry.TEXT_TOOLS]


@pytest.mark.confirmation
def test_allow_patient_identity_and_approve_it_with_case_work(
    page, demo, sign_in_as, settings, live_server, view
):
    settings.PUBLIC_URL = "https://lab.example"
    settings.ASSISTANT_DEMO_CLIENTS = (CLIENT_ID,)
    settings.CSRF_TRUSTED_ORIGINS = [live_server.url]
    admin = User.objects.get(username="demo_admin")
    Policy.objects.create(changed_by=admin, is_enabled=True, roles=["supervisor", "admin"])
    callback = live_server.url.replace("localhost", "127.0.0.1") + reverse("health")
    registration = Client.objects.create(
        client_id=CLIENT_ID,
        name="Example reader",
        redirect_uris=[callback],
        changed_by=admin,
        agreement="Agreement EX-01 with Example Assistant Services.",
        agreed_by=admin,
        agreed_at=timezone.now(),
        case_work=True,
    )

    sign_in_as("admin")
    page.goto(reverse("assistants:client-edit", args=[registration.pk]))
    form = page.get_by_role("main")
    field(form, "Allow patient identity").check()
    field(form, "Reason").fill("Pilot of patient identity")
    if field(form, "Your password").count():
        field(form, "Your password").fill(demo.password)
    form.get_by_role("button", name="Save changes").click()
    expect(page.get_by_text("Assistant access saved.")).to_be_visible()
    main = page.get_by_role("main")
    expect(main.get_by_role("table", name="Registered assistants")).to_contain_text(
        "With patient identity"
    )
    expect(main).to_contain_text(
        "Patient identity: only connections a person who holds Can view patient information "
        "approved for it with case work, through Example reader."
    )
    fits(page)
    notes_sit_under_their_values(page)

    page.route(
        "**/oauth/authorize*",
        lambda route: route.continue_(
            headers={**route.request.headers, "X-Forwarded-Proto": "https"}
        ),
    )
    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": callback,
        "resource": settings.PUBLIC_URL + "/mcp",
        "response_type": "code",
        "code_challenge_method": "S256",
        "code_challenge": "b" * 43,
        "state": "synthetic-state",
    }
    page.goto(reverse("assistants:authorize") + "?" + urlencode(params))
    main = page.get_by_role("main")
    notice = main.get_by_role("status").filter(has_text="allows case work")
    expect(notice).to_contain_text("It also allows patient identity")
    expect(notice).to_contain_text("Find a patient by number or identifier")
    expect(notice).to_contain_text("Reveal a detail of a case's patient")
    expect(notice).to_contain_text("Reveal a case's clinical age at collection")
    expect(notice).to_contain_text("Reveal a part's container label")
    identity = field(main, "Also allow patient identity for this connection")
    expect(identity).not_to_be_checked()
    fits(page)
    # Patient identity alone keeps the page, with the choice and a message.
    identity.check()
    if field(page, "Your password").count():
        field(page, "Your password").fill(demo.password)
    page.get_by_role("button", name="Approve connection").click()
    expect(main).to_contain_text("Also allow case work to allow patient identity.")
    expect(field(main, "Also allow patient identity for this connection")).to_be_checked()
    assert not Connection.objects.filter(user=admin).exists()
    field(main, "Also allow case work for this connection").check()
    if field(page, "Your password").count():
        field(page, "Your password").fill(demo.password)
    page.get_by_role("button", name="Approve connection").click()
    expect(page).to_have_url(re.compile(re.escape(callback) + r"\?code=.+state=synthetic-state"))
    row = Connection.objects.get(user=admin)
    assert row.case_work is True and row.patient_identity is True and row.clinical_text is False
    usable = [name for name in registry.CASE_TOOLS if registry.TOOLS[name].usable_by(admin)]
    assert row.tools == [*registry.BASE_TOOLS, *usable, *registry.PATIENT_TOOLS]


@pytest.mark.confirmation
def test_approve_clinical_text_and_patient_identity_for_signed_text(
    page, demo, sign_in_as, settings, live_server, view
):
    settings.PUBLIC_URL = "https://lab.example"
    settings.ASSISTANT_DEMO_CLIENTS = (CLIENT_ID,)
    settings.CSRF_TRUSTED_ORIGINS = [live_server.url]
    admin = User.objects.get(username="demo_admin")
    Policy.objects.create(changed_by=admin, is_enabled=True, roles=["supervisor", "admin"])
    callback = live_server.url.replace("localhost", "127.0.0.1") + reverse("health")
    Client.objects.create(
        client_id=CLIENT_ID,
        name="Example reader",
        redirect_uris=[callback],
        changed_by=admin,
        agreement="Agreement EX-01 with Example Assistant Services.",
        agreed_by=admin,
        agreed_at=timezone.now(),
        case_work=True,
        clinical_text=True,
        patient_identity=True,
    )

    sign_in_as("admin")
    page.goto(reverse("assistants:settings"))
    main = page.get_by_role("main")
    lookups = main.get_by_role("table", name="What a connection can read")
    signed = lookups.get_by_role("row").filter(has_text="read_report_version")
    expect(signed).to_contain_text(
        "Signed text: only connections a person who holds Can view patient information approved "
        "for clinical text and patient identity with case work, through Example reader."
    )
    expect(signed).to_contain_text("Clinical text (patient information): Diagnoses (Parts,")
    fits(page)
    notes_sit_under_their_values(page)

    page.route(
        "**/oauth/authorize*",
        lambda route: route.continue_(
            headers={**route.request.headers, "X-Forwarded-Proto": "https"}
        ),
    )
    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": callback,
        "resource": settings.PUBLIC_URL + "/mcp",
        "response_type": "code",
        "code_challenge_method": "S256",
        "code_challenge": "c" * 43,
        "state": "synthetic-state",
    }
    page.goto(reverse("assistants:authorize") + "?" + urlencode(params))
    main = page.get_by_role("main")
    notice = main.get_by_role("status").filter(has_text="allows case work")
    expect(notice).to_contain_text(
        "If you allow both clinical text and patient identity, the assistant can also do these "
        "as you, one signed report version at a time:"
    )
    expect(notice).to_contain_text("Read a signed report version")
    fits(page)
    for name in ("case work", "clinical text", "patient identity"):
        field(main, f"Also allow {name} for this connection").check()
    if field(page, "Your password").count():
        field(page, "Your password").fill(demo.password)
    page.get_by_role("button", name="Approve connection").click()
    expect(page).to_have_url(re.compile(re.escape(callback) + r"\?code=.+state=synthetic-state"))
    row = Connection.objects.get(user=admin)
    assert row.case_work and row.clinical_text and row.patient_identity
    assert row.tools[-1] == "read_report_version"


@pytest.mark.confirmation
def test_administrator_ends_a_connection_with_a_reason(page, demo, sign_in_as, view):
    sign_in_as("admin")
    row = Connection.objects.create(
        user=User.objects.get(username="demo_supervisor"),
        client_name="Example reader",
        client_id=CLIENT_ID,
        redirect_uri="https://assistant.example/return",
        resource="https://lab.example/mcp",
        tools=["whoami"],
        expires_at=timezone.now() + timedelta(days=30),
    )
    page.goto(reverse("assistants:all-connections"))
    fits(page)
    page.get_by_role("link", name=re.compile("End connection to Example reader")).click()
    main = page.get_by_role("main")
    expect(main).to_contain_text("demo_supervisor")
    field(main, "Reason").fill("Retiring this assistant")
    field(main, "Your password").fill(demo.password)
    main.get_by_role("button", name="End connection").click()
    expect(page.get_by_text("Ended the connection to Example reader.")).to_be_visible()
    row.refresh_from_db()
    assert row.ended_by.username == "demo_admin" and row.end_reason == "Retiring this assistant"


def test_an_account_that_may_not_connect_is_told_why(page, demo, sign_in_as, settings, view):
    settings.PUBLIC_URL = "https://lab.example"
    # The seeded demonstration is sealed, so only the listed client IDs get past the request check.
    settings.ASSISTANT_DEMO_CLIENTS = ("https://reader.example/client.json",)
    sign_in_as("billing")
    user = User.objects.get(username="demo_billing")
    Policy.objects.create(
        changed_by=user, is_enabled=True, roles=["supervisor"], metadata_hosts=["reader.example"]
    )
    page.route(
        "**/oauth/authorize*",
        lambda route: route.continue_(
            headers={**route.request.headers, "X-Forwarded-Proto": "https"}
        ),
    )
    params = {"client_id": "https://reader.example/client.json", "response_type": "code"}
    page.goto(reverse("assistants:authorize") + "?" + urlencode(params))
    main = page.get_by_role("main")
    expect(main).to_contain_text("Your account may not connect an assistant")
    expect(main).not_to_contain_text("invalid or has expired")
    fits(page)
    page.screenshot(path=f"/tmp/pl-assist-refused-{view.viewport['width']}-{view.theme}.png")
