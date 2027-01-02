"""Navigation contract (docs/ui-standards.md section 3 and section 11).

Every named route is classified exactly once: a page that marks one sidebar or portal item (the
mapping in core/templatetags/navigation.py), an account page in the user's shell that marks none,
an entrance page without the shell, or an endpoint that is not a page. Routes that render without
URL arguments (lists, overviews, create forms) are rendered and must mark exactly their declared
item; routes that need a record are checked through the declaration, because the same tag sets
the mark on every page from the resolved view name.
"""

import html
import re

import pytest
from django.contrib.auth.models import AnonymousUser, Group, Permission
from django.core.exceptions import SuspiciousOperation
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.urls import NoReverseMatch, get_resolver, reverse
from django.urls.resolvers import URLResolver
from django.views.defaults import bad_request

from accounts.models import User
from accounts.roles import RESCREEN_CYTOLOGY_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY
from clients.models import Client, Clinician, ClinicianAffiliation, PortalAccess
from core.templatetags.navigation import (
    ACCOUNT_ROUTES,
    ITEMS,
    PORTAL_NAV,
    ROUTE_ITEMS,
    SECTION_TABS,
    SHARED_ROUTES,
    STAFF_MENU_ROLES,
    STAFF_NAV,
    STAFF_SECTIONS,
)

pytestmark = pytest.mark.django_db

# allauth pages in the centred entrance layout: no shell, no navigation.
ENTRANCE_ROUTES = {
    "account_login",
    "account_request_login_code",
    "account_confirm_login_code",
    "account_signup",
    "account_inactive",
    "account_reset_password",
    "account_reset_password_done",
    "account_reset_password_from_key",
    "account_reset_password_from_key_done",
    "account_confirm_email",
    "account_email_verification_sent",
    "account_reauthenticate",
    "mfa_authenticate",
    "mfa_reauthenticate",
}

# Not pages: POST-only actions that redirect, and downloads, PDFs, archives and probes.
NON_PAGE_ROUTES = {
    # Assistant access: the protocol, token and discovery addresses answer machines, and ending
    # one's own connection is a POST from Assistant connections.
    "assistants:mcp",
    "assistants:token",
    "assistants:protected",
    "assistants:authorization-server",
    "assistants:disconnect",
    "announcement-withdraw",
    "lab-logo-remove",
    "lab-logo-image",
    "lab-certificate-remove",
    "health",
    "lookup",
    "preference",
    "account-session",
    "account-session-continue",
    "account-session-keep",
    "account-session-sign-out",
    "account-sessions-sign-out-others",
    "ready",
    "mfa_download_recovery_codes",
    # Single sign-on: redirects to the provider and back (accounts.single_sign_on_views)
    "account-sso-start",
    "account-sso-callback",
    # Attachments and signed report versions: binary downloads
    "attachments:download",
    "reports:download",
    "reports:download_data",
    "portal:download",
    "portal:download_data",
    "portal:order-requisition",
    "portal_orders:requisition",
    "cytology:statistics-csv",
    "portal:report-notices",  # POST-only change on portal Home
    # Patients: a reveal is a POST answered with one detail (an HTMX fragment, or a small page
    # without JavaScript) on the patient's page
    "patients:reveal",
    "patients:identifier-reveal",
    "patients:correction-reveal",
    # Emergency access: ending a use is a POST that returns to the case
    "emergency:end",
    # Access review: POST-only reveal on the patient report.
    "access_review:reveal",
    # Charge lines: POST-only actions on a case's Charge lines, and an export's CSV file.
    "billing:lines-make",
    "billing:lines-review",
    "billing:export-file",
    # Import and export: CSV downloads.
    "dataimport:export",
    "dataimport:example",
}

# Items whose label is not the title (h1) of the page they open, with the title expected. The
# portal home is titled with the signed-in organization's own name. Stale entries fail the test.
TITLE_MISMATCHES = {"portal-home": "Example Clinic"}

STAFF_KEYS = {item.key for item in STAFF_NAV}
PORTAL_KEYS = {item.key for item in PORTAL_NAV}


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    """Render real templates without a collectstatic manifest."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def admin_user(staff):
    return staff("nav-admin", "admin")


@pytest.fixture
def patient_biller(staff):
    """New charge export needs billing with the explicit patient grant: its file holds patient
    details."""
    user = staff("nav-biller", "billing")
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )
    return user


@pytest.fixture
def patient_supervisor(staff):
    """Only the patient comparison pages need this explicit grant."""
    user = staff("nav-supervisor", "supervisor")
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )
    return user


@pytest.fixture
def disposal_authorizer(staff):
    """Authorizing a disposal needs the explicit grant."""
    user = staff("nav-disposer", "supervisor")
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="authorize_disposal")
    )
    return user


@pytest.fixture
def access_reviewer(staff):
    """Only the access review pages need the explicit grant."""
    user = staff("nav-reviewer", "supervisor")
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="review_access_records")
    )
    return user


@pytest.fixture
def cytology_supervisor(staff):
    user = staff("nav-cytology-supervisor", "billing")
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename=SUPERVISE_CYTOLOGY_CAPABILITY
        )
    )
    return user


@pytest.fixture
def signing_pathologist(staff):
    user = staff("nav-signer", "pathologist")
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="sign_out_cases")
    )
    return user


@pytest.fixture
def client_user(db):
    return User.objects.create_user(
        "nav-client",
        "nav-client@example.invalid",
        "test-password-729!",
        client=Client.objects.create(name="Example Clinic"),
    )


def route_names(resolver=None, namespace=None):
    """Every named route outside Django admin, as view names (namespace:name)."""
    resolver = resolver or get_resolver()
    for pattern in resolver.url_patterns:
        if isinstance(pattern, URLResolver):
            ns = namespace
            if pattern.namespace:
                ns = f"{namespace}:{pattern.namespace}" if namespace else pattern.namespace
            if ns == "admin":
                continue
            yield from route_names(pattern, ns)
        elif pattern.name:
            yield f"{namespace}:{pattern.name}" if namespace else pattern.name


def no_argument_url(name):
    try:
        return reverse(name)
    except NoReverseMatch:
        return None


def text(fragment):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def region(content, start):
    page = content.decode()
    begin = page.find(start)
    return page[begin : page.index("</nav>", begin)] if begin >= 0 else None


def sidebar_current(response):
    nav = region(response.content, '<div class="vr-sidenav')
    assert nav is not None, "staff shell expected"
    return [
        text(label)
        for label in re.findall(
            r'<a class="vr-navlink"[^>]*aria-current="page"[^>]*>(.*?)</a>', nav, re.S
        )
    ]


def portal_current(response):
    nav = region(response.content, '<nav class="vr-portal-nav"')
    assert nav is not None, "portal shell expected"
    return [
        text(label)
        for label in re.findall(r'<a class="nav-link"[^>]*aria-current="page"[^>]*>(.*?)</a>', nav)
    ]


def heading(response):
    match = re.search(r"<h1\b[^>]*>(.*?)</h1>", response.content.decode(), re.S)
    return text(match.group(1)) if match else None


def test_every_route_is_classified_exactly_once():
    names = set(route_names())
    classes = {
        "item": set(ROUTE_ITEMS),
        "account": set(ACCOUNT_ROUTES),
        "entrance": ENTRANCE_ROUTES,
        "not a page": NON_PAGE_ROUTES,
    }
    problems = []
    for name in sorted(names):
        found = [label for label, members in classes.items() if name in members]
        if len(found) != 1:
            problems.append(f"{name}: {found or 'unclassified'}")
    for label, members in classes.items():
        problems += [f"{name}: declared as {label} but not a route" for name in members - names]
    # Django admin renders its own chrome; its item only links there. allauth registers the
    # request-a-code page only when emailed sign-in codes are enabled.
    optional = {
        "admin:index: declared as item but not a route",
        "account_request_login_code: declared as entrance but not a route",
    }
    problems = [p for p in problems if p not in optional]
    assert not problems, "\n".join(problems)


def test_staff_addendum_marks_worklist():
    assert ROUTE_ITEMS["reports:add_addendum"] == "worklist"


def test_marker_editors_mark_worklist():
    assert ROUTE_ITEMS["signout:marker-slide"] == "worklist"
    assert ROUTE_ITEMS["signout:marker-completion"] == "worklist"


def test_staff_amendment_marks_worklist():
    assert ROUTE_ITEMS["reports:amend"] == "worklist"


def test_cytology_case_pages_mark_cases():
    routes = "case part part-record direct cell-block preparation screening-action".split()
    for route in routes:
        assert ROUTE_ITEMS[f"cytology:{route}"] == "cases", route
    for route in "gynecology gynecology-action".split():
        assert ROUTE_ITEMS[f"cytology:{route}"] == "cases"
        assert SHARED_ROUTES[f"cytology:{route}"] == {"screening"}
    assert ROUTE_ITEMS["cytology:screening"] == "screening"
    for route in ("rescreen", "rescreen-action"):
        assert ROUTE_ITEMS[f"cytology:{route}"] == "rescreening"
        assert SHARED_ROUTES[f"cytology:{route}"] == {"cases"}
    assert ROUTE_ITEMS["reports:gynecology-sign"] == "cases"


def test_shared_routes_name_declared_routes_and_other_items():
    for route, alternatives in SHARED_ROUTES.items():
        assert route in ROUTE_ITEMS, route
        assert alternatives and alternatives <= STAFF_KEYS, route
        assert ROUTE_ITEMS[route] not in alternatives, route


def test_every_staff_destination_has_an_explicit_menu_rule_and_one_section():
    grouped = [key for _, _, keys in STAFF_SECTIONS for key in keys]
    assert len(grouped) == len(set(grouped))
    assert set(grouped) == set(STAFF_MENU_ROLES) == STAFF_KEYS


# Every staff role reads these.
COMMON_MENU = {
    "dashboard",
    "clients",
    "clinicians",
    "patients",
    "scan",
    "cases",
    "lab-profile",
    "reference-data",
    "clinical-tests",
    "referral-laboratories",
    "turnaround",
    "retention-rules",
    "archive",
    "code-systems",
    "send-outs",
}
# The roles that keep clinicians also see the identifier schemes they choose from.
CLINICIAN_KEEPER_MENU = COMMON_MENU | {"identifier-schemes", "deficiency-reasons", "deficiencies"}
CLIENT_SERVICES_MENU = CLINICIAN_KEEPER_MENU | {
    "report-delivery",
    "unopened-reports",
    "amended-reports",
    "client-orders",
    "outage-receipts",
    "import-export",
}
ROLE_MENUS = {
    "supervisor": CLIENT_SERVICES_MENU
    | {
        "amendment-categories",
        "remote-sites",
        "report-section-codes",
        "grossing",
        "processing",
        "microtomy",
        "staining",
        "stain-runs",
        "clinical-work",
        "clinical-review",
        "worklist",
        "unassigned",
        "uncoded",
        "label-layouts",
        "quality",
        "locations",
        "text-snippets",
        "charge-lines",
        "charge-rules",
        "reportable-cases",
        "reportable-lists",
    },
    "histotechnologist": COMMON_MENU | {"processing", "microtomy", "staining", "stain-runs"},
    "cytotechnologist": COMMON_MENU | {"screening", "my-workload"},
    "pathologist": COMMON_MENU
    | {
        "grossing",
        "clinical-work",
        "clinical-review",
        "worklist",
        "unassigned",
        "uncoded",
        "text-snippets",
        "reportable-cases",
    },
    "client_services": CLIENT_SERVICES_MENU,
    "billing": COMMON_MENU | {"charge-lines", "charge-rules"},
    "admin": STAFF_KEYS
    - {
        "accounts-roles",
        "access-review",
        "workload-limits",
        "rescreening",
        "correlation",
        "cytology-statistics",
    },
}


def sidebar_links(response):
    nav = region(response.content, '<div class="vr-sidenav')
    assert nav is not None
    links = re.findall(r'<a class="vr-navlink" href="([^"]+)"', nav)
    assert len(links) == len(set(links)), "Menu destinations must not repeat"
    return {html.unescape(link) for link in links}


def menu_urls(keys):
    return {reverse(ITEMS[key].url_name) for key in keys}


@pytest.mark.parametrize("role", ROLE_MENUS)
def test_staff_menu_matches_work_capabilities_and_every_destination_opens(client, staff, role):
    client.force_login(staff(f"menu-{role}", role))
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    assert sidebar_links(response) == menu_urls(ROLE_MENUS[role])
    nav = region(response.content, '<div class="vr-sidenav')
    # Hidden destinations must not leave empty headings or inaccessible list labels behind.
    for key, label, keys in STAFF_SECTIONS:
        if label:
            assert (f'id="vr-nav-{key}"' in nav) == bool(set(keys) & ROLE_MENUS[role])
    for url in sidebar_links(response):
        assert client.get(url).status_code == 200, (role, url)


def test_combined_roles_and_revocations_change_the_next_menu(client, staff):
    user = staff("combined-menu", "histotechnologist")
    user.groups.add(Group.objects.get_or_create(name="admin")[0])
    client.force_login(user)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["admin"])
    user.groups.remove(Group.objects.get(name="admin"))
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(
        ROLE_MENUS["histotechnologist"]
    )


@pytest.mark.parametrize("group_grant", [False, True])
def test_a_capability_adds_only_its_declared_items(client, staff, group_grant, monkeypatch):
    """A capability opens only the items CAPABILITY_ITEMS names for it, and a
    group named like it grants nothing."""
    from django.contrib.contenttypes.models import ContentType

    from accounts import roles

    monkeypatch.setitem(roles.CAPABILITIES, "example_capability", "Can do an example")
    permission = Permission.objects.create(
        codename="example_capability",
        name="Can do an example",
        content_type=ContentType.objects.get_for_model(User),
    )
    supervisor = staff("capability-menu", "supervisor")
    grants = supervisor.groups.get().permissions if group_grant else supervisor.user_permissions
    client.force_login(supervisor)
    grants.add(permission)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["supervisor"])
    supervisor.groups.add(Group.objects.create(name="example_capability"))
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["supervisor"])


@pytest.mark.parametrize("group_grant", [False, True])
def test_review_grant_adds_only_access_review(client, staff, group_grant):
    user = staff("review-menu", "billing")
    permission = Permission.objects.get(
        content_type__app_label="accounts", codename="review_access_records"
    )
    grants = user.groups.get().permissions if group_grant else user.user_permissions
    client.force_login(user)
    grants.add(permission)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(
        ROLE_MENUS["billing"] | {"access-review"}
    )
    assert client.get(reverse("access_review:workspace")).status_code == 200
    grants.remove(permission)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["billing"])
    assert client.get(reverse("access_review:workspace")).status_code == 403


@pytest.mark.parametrize("codename", ["record_clinical_results", "review_clinical_results"])
@pytest.mark.parametrize("group_grant", [False, True])
def test_a_grant_on_clinical_results_adds_only_their_two_lists(
    client, staff, group_grant, codename
):
    user = staff("results-menu", "histotechnologist")
    permission = Permission.objects.get(content_type__app_label="accounts", codename=codename)
    grants = user.groups.get().permissions if group_grant else user.user_permissions
    client.force_login(user)
    grants.add(permission)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(
        ROLE_MENUS["histotechnologist"] | {"clinical-work", "clinical-review"}
    )
    lists = [reverse("clinical:work"), reverse("clinical:to-review")]
    assert [client.get(url).status_code for url in lists] == [200, 200]
    grants.remove(permission)
    assert [client.get(url).status_code for url in lists] == [403, 403]


@pytest.mark.parametrize("group_grant", [False, True])
def test_the_patient_capability_changes_no_menu_item(client, staff, group_grant):
    supervisor = staff("patient-capability-menu", "supervisor")
    permission = Permission.objects.get(
        content_type__app_label="accounts", codename="view_patient_information"
    )
    grants = supervisor.groups.get().permissions if group_grant else supervisor.user_permissions
    client.force_login(supervisor)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["supervisor"])
    grants.add(permission)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["supervisor"])
    grants.remove(permission)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["supervisor"])


@pytest.mark.parametrize("group_grant", [False, True])
def test_rescreen_grant_adds_rescreening_and_own_workload_only(client, staff, group_grant):
    user = staff("rescreen-menu", "billing")
    permission = Permission.objects.get(
        content_type__app_label="accounts", codename=RESCREEN_CYTOLOGY_CAPABILITY
    )
    grants = user.groups.get().permissions if group_grant else user.user_permissions
    client.force_login(user)
    grants.add(permission)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(
        ROLE_MENUS["billing"] | {"rescreening", "my-workload"}
    )
    assert client.get(reverse("cytology:rescreening")).status_code == 200
    assert client.get(reverse("cytology:workload")).status_code == 200
    assert client.get(reverse("cytology:screening")).status_code == 403
    assert client.get(reverse("cytology:rescreen-policy")).status_code == 403
    grants.remove(permission)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["billing"])
    assert client.get(reverse("cytology:rescreening")).status_code == 403
    assert client.get(reverse("cytology:workload")).status_code == 403


def test_hidden_readable_page_does_not_restore_its_menu_or_grant_actions(client, staff):
    client.force_login(staff("technologist-related", "histotechnologist"))
    response = client.get(reverse("record-retention"))
    assert response.status_code == 200  # staff keep read access to pages outside their menu
    assert sidebar_links(response) == menu_urls(ROLE_MENUS["histotechnologist"])
    assert sidebar_current(response) == []
    assert client.get(reverse("clients:client-create")).status_code == 403
    assert client.post(reverse("clients:client-create"), {}).status_code == 403
    assert client.get(reverse("announcement-list")).status_code == 403


@pytest.mark.parametrize(
    "kind", ["anonymous", "inactive", "client", "roleless", "owner", "superuser"]
)
def test_staff_menu_respects_account_boundaries(staff, kind):
    user = AnonymousUser() if kind == "anonymous" else User.objects.create_user(f"boundary-{kind}")
    if kind == "inactive":
        user.groups.add(Group.objects.get_or_create(name="admin")[0])
        user.is_active = False
    elif kind == "client":
        user.client = Client.objects.create(name="Example menu client")
        user.groups.add(Group.objects.get_or_create(name="admin")[0])
        user.is_staff = user.is_superuser = True
    elif kind in {"owner", "superuser"}:
        user.is_superuser = True
        user.is_staff = kind == "owner"
    request = RequestFactory().get("/")
    request.user = user
    rendered = render_to_string("includes/nav_staff.html", {"request": request})
    links = re.findall(r'<a class="vr-navlink" href="([^"]+)"', rendered)
    assert links == ([reverse("admin:index")] if kind == "owner" else [])


def test_pages_without_arguments_mark_their_declared_item(
    client,
    admin_user,
    client_user,
    patient_supervisor,
    access_reviewer,
    signing_pathologist,
    cytology_supervisor,
    disposal_authorizer,
    patient_biller,
):
    # A new order needs an account the laboratory set up to submit orders.
    clinician = Clinician.objects.create(family_name="Example-Hale")
    ClinicianAffiliation.objects.create(clinician=clinician, client=client_user.client)
    PortalAccess.objects.create(
        user=client_user,
        client=client_user.client,
        whole_organization=True,
        ordering_clinician=clinician,
    )
    rendered = 0
    for name, key in ROUTE_ITEMS.items():
        url = no_argument_url(name) if not name.startswith("admin:") else None
        if url is None:
            continue  # needs a record: covered by the declaration test above
        portal = key in PORTAL_KEYS
        account = client_user if portal else admin_user
        if name in {"patients:merge", "patients:duplicates"}:
            account = patient_supervisor
        elif name in {
            "reports:amendment_worklist",
            "reports:clinical_to_sign",
            "reports:corrected_results",
            "further_work:waiting",
            "further_work:awaiting",
        }:
            account = signing_pathologist
        elif key == "access-review":
            account = access_reviewer
        elif name == "archive:disposal-authorize":
            account = disposal_authorizer
        elif name == "billing:export-create":
            account = patient_biller
        elif key in {"workload-limits", "rescreening", "correlation", "cytology-statistics"}:
            account = cytology_supervisor
        client.force_login(account)
        response = client.get(url)
        assert response.status_code == 200, (name, response.status_code)
        current = portal_current(response) if portal else sidebar_current(response)
        assert current == [ITEMS[key].label], (name, current)
        rendered += 1
    assert rendered >= 8  # every list, overview and create form; fewer means routes went missing


def test_item_labels_equal_their_page_titles(
    client, admin_user, client_user, access_reviewer, cytology_supervisor
):
    readers = {
        "access-review": access_reviewer,
        "workload-limits": cytology_supervisor,
        "rescreening": cytology_supervisor,
        "correlation": cytology_supervisor,
        "cytology-statistics": cytology_supervisor,
    }
    problems = []
    for item in STAFF_NAV + PORTAL_NAV:
        if item.url_name.startswith("admin:"):
            continue
        reader = readers.get(item.key, admin_user)
        client.force_login(client_user if item.key in PORTAL_KEYS else reader)
        title = heading(client.get(reverse(item.url_name)))
        expected = TITLE_MISMATCHES.get(item.key, item.label)
        if title != expected:
            problems.append(f"{item.key}: label {item.label!r}, page title {title!r}")
        if item.key in TITLE_MISMATCHES and title == item.label:
            problems.append(f"{item.key}: matches now; delete it from TITLE_MISMATCHES")
    assert not problems, "\n".join(problems)


def test_account_pages_keep_the_shell_and_mark_nothing(client, admin_user, client_user):
    url = reverse("account_change_password")
    client.force_login(admin_user)
    assert sidebar_current(client.get(url)) == []
    client.force_login(client_user)
    assert portal_current(client.get(url)) == []


def test_error_pages_keep_the_shell_for_signed_in_users(client, admin_user, client_user):
    missing = "/no-such-page/"
    anonymous = client.get(missing)
    assert anonymous.status_code == 404
    assert b"vr-entrance" in anonymous.content and b"vr-sidenav" not in anonymous.content
    assert heading(anonymous) == "Page not found"

    client.force_login(admin_user)
    signed_in = client.get(missing)
    assert signed_in.status_code == 404
    assert sidebar_current(signed_in) == [] and heading(signed_in) == "Page not found"

    client.force_login(client_user)
    denied = client.get(reverse("clients:client-list"))
    assert denied.status_code == 403
    assert portal_current(denied) == []
    assert heading(denied) == "You do not have access to this page"

    request = RequestFactory().get("/")
    request.user = admin_user
    request.session = {}
    rejected = bad_request(request, SuspiciousOperation())
    assert rejected.status_code == 400
    assert sidebar_current(rejected) == []
    assert heading(rejected) == "The request could not be accepted"


def test_section_tabs_stay_under_one_item_and_mark_the_open_list(
    client, admin_user, access_reviewer, signing_pathologist
):
    for tab_set in SECTION_TABS.values():
        owners = {ROUTE_ITEMS[tab.url_name] for tab in tab_set.tabs}
        assert len(owners) == 1 and owners <= STAFF_KEYS, tab_set.label
        readers = {"access-review": access_reviewer, "worklist": signing_pathologist}
        client.force_login(readers.get(next(iter(owners)), admin_user))
        for tab in tab_set.tabs:
            nav = region(client.get(reverse(tab.url_name)).content, '<nav class="vr-section-tabs"')
            current = re.findall(r'aria-current="page">(.*?)</a>', nav)
            assert current == [tab.label], (tab.url_name, current)


@pytest.mark.parametrize("kind", ["marker-choice", "marker-panel", "gynecology-choice"])
def test_versioned_reference_routes_stay_under_reference_data(kind):
    for action in ("list", "create", "detail", "edit", "history"):
        assert ROUTE_ITEMS[f"catalog:{kind}-{action}"] == "reference-data"


def test_gynecology_authority_routes_stay_under_reference_data():
    for action in ("list", "detail", "grant", "withdraw"):
        assert ROUTE_ITEMS[f"catalog:gynecology-authority-{action}"] == "reference-data"


def test_follow_up_tabs_respect_direct_pathologist_membership_and_signing_capability(
    client, staff, signing_pathologist
):
    worklist = reverse("signout:worklist")
    client.force_login(staff("navigation-pathologist", "pathologist"))
    body = client.get(worklist).content.decode()
    assert reverse("further_work:waiting") in body
    assert reverse("further_work:awaiting") not in body
    assert reverse("reports:amendment_worklist") not in body
    assert reverse("reports:corrected_results") not in body
    assert reverse("reports:clinical_to_sign") not in body

    client.force_login(signing_pathologist)
    body = client.get(worklist).content.decode()
    assert reverse("further_work:waiting") in body
    assert reverse("further_work:awaiting") in body
    assert reverse("reports:amendment_worklist") in body
    assert reverse("reports:corrected_results") in body
    assert reverse("reports:clinical_to_sign") in body

    client.force_login(staff("navigation-admin", "admin"))
    body = client.get(worklist).content.decode()
    assert reverse("further_work:waiting") not in body
    assert reverse("further_work:awaiting") not in body


def test_intraoperative_routes_stay_under_cases():
    for route in ("history", "receive", "correct", "result", "void", "correlate"):
        assert ROUTE_ITEMS[f"intraoperative:{route}"] == "cases"
