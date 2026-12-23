"""What the security settings page states (core.security_settings.in_force): each statement is
read from the running configuration or the database, and the claims about sessions are proven
against the real middleware."""

import pytest
from allauth.account import app_settings as account_settings
from allauth.mfa.models import Authenticator
from django.conf import settings
from django.contrib.auth.models import Group, Permission
from django.core.cache import cache
from django.test import Client as BrowserClient
from django.test import override_settings
from django.urls import reverse

from accounts.models import User
from accounts.roles import has_capability
from core import patient_information
from core.security_settings import (
    CHANGED,
    SOURCES,
    duration_text,
    in_force,
    patient_capability_holders,
)

pytestmark = pytest.mark.django_db

PASSWORD = "test-password-729!"
NEW_PASSWORD = "another-password-418?"
GROUP_KEYS = {"sign-in", "sessions", "records", "patient-information", "connection"}
DEFAULT_ENGINE = "django.core.cache.backends.locmem.LocMemCache"  # a per-process cache


@pytest.fixture(autouse=True)
def clean_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    """Render real templates without a collectstatic manifest, and without the HTTPS redirect."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    settings.SECURE_SSL_REDIRECT = False


def assert_changed(key, *names):
    """The fact is the changed-configuration fact: it names exactly `names` and states nothing
    else. Returns everything the fact says, lowered, for the absence checks of the caller."""
    item = fact(key)
    assert item.value == CHANGED
    assert item.source == "configuration"
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]
    assert item.note.endswith(f"Check {listed} in config/settings.py."), item.note
    return f"{item.value} {item.note}".lower()


def facts():
    return {fact.key: fact for group in in_force() for fact in group.facts}


def fact(key):
    return facts()[key]


# duration_text


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (1209600, "2 weeks"),
        (604800, "1 week"),
        (86400, "1 day"),
        (3600, "1 hour"),
        (300, "5 minutes"),
        (60, "1 minute"),
        (90, "90 seconds"),
        (1, "1 second"),
    ],
)
def test_duration_text(seconds, text):
    assert duration_text(seconds) == text


# the structure of what is stated


def test_every_group_key_and_source_is_valid_and_no_fact_claims_a_standard():
    groups = in_force()
    assert {group.key for group in groups} == GROUP_KEYS
    assert [group.key for group in groups] == [
        "sign-in",
        "sessions",
        "records",
        "patient-information",
        "connection",
    ]
    assert [group.title for group in groups] == [
        "Sign-in",
        "Sessions",
        "Records and history",
        "Patient information",
        "Connection",
    ]
    seen = set()
    for group in groups:
        assert group.title and group.facts
        for item in group.facts:
            assert item.key not in seen
            seen.add(item.key)
            assert item.source in SOURCES
            assert item.source_label == SOURCES[item.source]
            text = " ".join([item.label, item.value, item.note]).lower()
            for word in ("complian", "certif", "validat"):
                assert word not in text, (item.key, word)


# statements read from the configuration


def test_session_length_follows_the_laboratory_limits_and_the_release_cookie_age(db):
    from core.models import SessionLimit

    stated = fact("session-length")
    assert stated.value == "12 hours for staff and client portal accounts"
    assert stated.source == "session-limits" and "24 hours" in stated.note
    SessionLimit.objects.create(audience="portal", inactivity_minutes=15, maximum_hours=8)
    assert fact("session-length").value == "12 hours for staff, 8 hours for client portal accounts"
    assert fact("inactivity").value == (
        "30 minutes for staff, 15 minutes for client portal accounts"
    )
    with override_settings(SESSION_COOKIE_AGE=1800):
        stated = assert_changed("session-length", "SESSION_COOKIE_AGE")
    assert "30 minutes" not in stated


CODE_ENDS = "ends a sign-in with an emailed code"
CODE_KEEPS = "does not end a sign-in with an emailed code"
UNLESS = "Ends a password sign-in, unless Remember me was ticked"


def test_closing_the_browser_under_the_release_configuration():
    # A password sign-in follows Remember me; an emailed-code sign-in follows
    # SESSION_EXPIRE_AT_BROWSER_CLOSE (allauth sets the expiry only for a password sign-in).
    with override_settings(**SENDS):
        stated = fact("browser-close")
    assert stated.value == f"{UNLESS}; {CODE_KEEPS}" and stated.source == "person"
    assert stated.note == "Some browsers keep a session when they reopen the last one."
    with override_settings(**SENDS_NOTHING):
        assert fact("browser-close").value == UNLESS


@pytest.mark.parametrize(
    ("expire", "remember", "names"),
    [
        (True, None, ["SESSION_EXPIRE_AT_BROWSER_CLOSE"]),
        (False, False, ["ACCOUNT_SESSION_REMEMBER"]),
        (False, True, ["ACCOUNT_SESSION_REMEMBER"]),
        (True, False, ["ACCOUNT_SESSION_REMEMBER", "SESSION_EXPIRE_AT_BROWSER_CLOSE"]),
        (True, True, ["ACCOUNT_SESSION_REMEMBER", "SESSION_EXPIRE_AT_BROWSER_CLOSE"]),
    ],
)
def test_closing_the_browser_is_changed_when_expiry_or_remember_me_differ(expire, remember, names):
    with override_settings(
        SESSION_EXPIRE_AT_BROWSER_CLOSE=expire,
        ACCOUNT_SESSION_REMEMBER=remember,
        ACCOUNT_LOGIN_BY_CODE_ENABLED=True,
    ):
        stated = assert_changed("browser-close", *names)
    assert "ends" not in stated.replace("changed in", "") and "remember me" not in stated


def test_a_session_that_ends_with_the_browser_follows_remember_me_at_sign_in(make_staff):
    make_staff("remember-user", "admin")
    default = BrowserClient()
    assert (
        default.post(
            reverse("account_login"), {"login": "remember-user", "password": PASSWORD}
        ).status_code
        == 302
    )
    assert default.session.get_expire_at_browser_close() is True
    remembered = BrowserClient()
    assert (
        remembered.post(
            reverse("account_login"),
            {"login": "remember-user", "password": PASSWORD, "remember": "on"},
        ).status_code
        == 302
    )
    assert remembered.session.get_expire_at_browser_close() is False


def test_sign_in_by_code_follows_the_setting():
    with override_settings(**SENDS_NOTHING):
        assert fact("sign-in-code").value == "Off"
    with override_settings(ACCOUNT_LOGIN_BY_CODE_TIMEOUT=300, **SENDS):
        stated = fact("sign-in-code")
    assert stated.value == "On" and "5 minutes" in stated.note
    # The switch turned off while the deployment sends email is a changed configuration.
    with override_settings(**{**SENDS, "ACCOUNT_LOGIN_BY_CODE_ENABLED": False}):
        assert_changed("sign-in-code", "ACCOUNT_LOGIN_BY_CODE_ENABLED")


# A deployment with debug mode off, and one with it on, at startup (STARTUP_DEBUG,
# config/settings.py): the redirect and the secure cookie follow it.
REDIRECT = {"STARTUP_DEBUG": False, "SECURE_SSL_REDIRECT": True, "SESSION_COOKIE_SECURE": True}
NO_REDIRECT = {"STARTUP_DEBUG": True, "SECURE_SSL_REDIRECT": False, "SESSION_COOKIE_SECURE": False}
# A deployment that sends email, and one that does not (STARTUP_EMAIL_BACKEND).
SENDS = {
    "STARTUP_EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
    "ACCOUNT_LOGIN_BY_CODE_ENABLED": True,
}
SENDS_NOTHING = {
    "STARTUP_EMAIL_BACKEND": "django.core.mail.backends.dummy.EmailBackend",
    "ACCOUNT_LOGIN_BY_CODE_ENABLED": False,
}


def test_https_required_names_the_hsts_period():
    with override_settings(SECURE_HSTS_SECONDS=3600, **REDIRECT):
        stated = fact("https")
    assert stated.value == "Required" and "1 hour" in stated.note
    with override_settings(SECURE_HSTS_SECONDS=0, **REDIRECT):
        stated = fact("https")
    assert stated.value == "Required" and "only HTTPS" not in stated.note


def test_https_not_required_when_the_redirect_is_off():
    with override_settings(DEBUG=True, SECURE_HSTS_SECONDS=0, **NO_REDIRECT):
        stated = fact("https")
    assert stated.value == "Not required" and "only in debug mode" in stated.note


def test_content_security_policy_default_or_replaced():
    assert fact("content-security-policy").value == "The application's default"
    with override_settings(CONTENT_SECURITY_POLICY="default-src 'none'"):
        assert fact("content-security-policy").value == "Replaced by the deployment"


def test_session_cookie_wording_follows_the_secure_flag():
    with override_settings(SECURE_HSTS_SECONDS=0, DEBUG=False, **REDIRECT):
        stated = fact("session-cookie")
    assert stated.value == "Sent over HTTPS only and hidden from page scripts"
    assert stated.note == ""
    with override_settings(SECURE_HSTS_SECONDS=0, DEBUG=True, **NO_REDIRECT):
        stated = fact("session-cookie")
    assert stated.value == "Also sent over plain HTTP and hidden from page scripts"
    assert "local development" in stated.note
    with override_settings(SESSION_COOKIE_HTTPONLY=False):
        stated = assert_changed("session-cookie", "SESSION_COOKIE_HTTPONLY")
    assert "hidden from page scripts" not in stated


def test_password_rule_is_the_release_rule_and_any_other_is_changed():
    stated = fact("passwords")
    assert stated.value == (
        "At least 15 characters, or 8 where a second sign-in factor is required; common and "
        "expected passwords refused"
    )
    assert "The rule covers nobody now, so every new password needs 15 characters." in stated.note
    assert "No rule asks for kinds of characters" in stated.note
    validators = [
        {
            "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
            "OPTIONS": {"min_length": 12},
        }
    ]
    with override_settings(AUTH_PASSWORD_VALIDATORS=validators):
        stated = assert_changed("passwords", "AUTH_PASSWORD_VALIDATORS")
    assert "12" not in stated and "characters" not in stated
    with override_settings(AUTH_PASSWORD_VALIDATORS=[]):
        stated = assert_changed("passwords", "AUTH_PASSWORD_VALIDATORS")
    assert "6" not in stated and "any password" not in stated
    with override_settings(ACCOUNT_FORMS={}):
        stated = assert_changed("passwords", "ACCOUNT_FORMS")
    assert "states the rule" not in stated


def test_password_rule_names_whom_the_second_factor_rule_covers_now():
    from core.models import SecondFactorRule

    SecondFactorRule.objects.create(pk=1, staff=True, portal=True, revision=1)
    assert (
        "The rule now covers: every staff account; client portal accounts. Their new passwords "
        "need 8 characters; everyone else's need 15." in fact("passwords").note
    )


def test_failed_sign_in_limit_is_the_release_limit_and_any_other_is_changed():
    stated = fact("failed-sign-ins")
    assert stated.value == (
        "Refused for a time after 5 failures within 5 minutes for one username or email "
        "address, or 10 failures within a minute from one network address"
    )
    with override_settings(ACCOUNT_RATE_LIMITS={"login_failed": "3/10m/key"}):
        stated = assert_changed("failed-sign-ins", "ACCOUNT_RATE_LIMITS")
    assert "3 failures" not in stated and "10 minutes" not in stated
    with override_settings(ACCOUNT_RATE_LIMITS={"login_failed": False}):
        stated = assert_changed("failed-sign-ins", "ACCOUNT_RATE_LIMITS")
    assert "no limit" not in stated


def test_shared_count_note_belongs_to_the_database_cache_of_the_release():
    stated = fact("failed-sign-ins").note
    assert "every server process of the deployment counts the same attempts" in stated
    assert "keyed digest" in stated
    for caches in (
        {"default": {"BACKEND": DEFAULT_ENGINE}},
        {"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}},
        {"default": {**settings.CACHES["default"], "KEY_FUNCTION": None}},
        {"default": {**settings.CACHES["default"], "OPTIONS": {"MAX_ENTRIES": 300}}},
    ):
        with override_settings(CACHES=caches):
            stated = assert_changed("failed-sign-ins", "CACHES")
        assert "server process" not in stated and "not enforced" not in stated


# counts


@pytest.fixture
def make_staff(db):
    def make(name, *roles, **extra):
        user = User.objects.create_user(name, f"{name}@example.invalid", PASSWORD, **extra)
        for role in roles:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    return make


def second_factor_note():
    return fact("second-factor").note


def totp(user):
    return Authenticator.objects.create(user=user, type=Authenticator.Type.TOTP, data={})


def recovery(user):
    return Authenticator.objects.create(user=user, type=Authenticator.Type.RECOVERY_CODES, data={})


def test_second_factor_counts_staff_and_portal_accounts_separately(
    make_staff, client_org, portal_user
):
    enrolled = make_staff("mfa-staff")
    totp(enrolled)
    recovery(enrolled)
    make_staff("mfa-staff-codes-only")
    recovery(User.objects.get(username="mfa-staff-codes-only"))
    make_staff("mfa-staff-none")
    inactive = make_staff("mfa-inactive", is_active=False)
    totp(inactive)
    portal = portal_user(client_org, "mfa-portal")
    totp(portal)
    portal_user(client_org, "mfa-portal-none")
    note = second_factor_note()
    assert "Active staff accounts with one: 1 of 3." in note
    assert "Active client portal accounts with one: 1 of 2." in note


def test_second_factor_with_no_accounts(db):
    note = second_factor_note()
    assert "staff accounts with one: 0 of 0." in note
    assert "portal accounts with one: 0 of 0." in note


def test_the_records_facts_state_what_the_release_keeps(db):
    group = next(group for group in in_force() if group.key == "records")
    assert [item.key for item in group.facts] == ["change-history", "access-records", "kept-out"]
    stated = fact("change-history")
    assert stated.value == "Kept, never changed" and stated.source == "release"
    assert "database refuses to change or delete" in stated.note
    stated = fact("access-records")
    assert stated.value == "Recorded for each sensitive read"
    assert "never with what was shown" in stated.note
    assert "Can review access records" in stated.note
    assert "Can view patient information" in stated.note
    assert fact("kept-out").value == "Email, logs and audit details"


def test_no_fact_mentions_what_the_frame_does_not_have(db):
    """The frame has no ticket queue: no fact states one. Emergency access is stated by its own
    two facts only."""
    for group in in_force():
        for item in group.facts:
            text = " ".join([item.key, item.label, item.value, item.note]).lower()
            assert "ticket" not in text, item.key
            if item.key not in ("emergency-capability", "emergency-access"):
                assert "emergency" not in text, item.key


@pytest.fixture
def grant():
    return Permission.objects.get(
        codename="view_patient_information", content_type__app_label="accounts"
    )


def test_the_patient_information_facts_state_what_the_release_keeps(db):
    group = next(group for group in in_force() if group.key == "patient-information")
    assert [item.key for item in group.facts] == [
        "patient-capability",
        "patient-fields",
        "patient-reveal-confirmation",
        "emergency-capability",
        "emergency-access",
        "patient-kept-out",
        "patient-browser",
    ]
    stated = fact("emergency-capability")
    assert stated.label == "Can use emergency access" and stated.value == "0 active staff accounts"
    stated = fact("emergency-access")
    assert stated.value == "Cannot be started" and stated.source == "emergency-access"
    stated = fact("patient-capability")
    assert stated.label == "Can view patient information" and stated.source == "accounts"
    assert stated.value == "0 active staff accounts"
    assert "admin role included" in stated.note
    stated = fact("patient-kept-out")
    assert stated.value == "Email, logs, audit details and kept typing"
    assert "never what it held" in stated.note
    stated = fact("patient-browser")
    assert stated.value == "Not stored" and "no-store" in stated.note


def test_patient_capability_holders_count_each_account_once(make_staff, grant, client_org):
    assert patient_capability_holders() == 0
    direct = make_staff("holder-direct", "histotechnologist")
    direct.user_permissions.add(grant)
    through_group = make_staff("holder-group", "client_services")
    group = Group.objects.create(name="patient-viewers")
    group.permissions.add(grant)
    through_group.groups.add(group)
    both = make_staff("holder-both", "supervisor")
    both.user_permissions.add(grant)
    both.groups.add(group)
    assert patient_capability_holders() == 3

    inactive = make_staff("holder-inactive", is_active=False)
    inactive.user_permissions.add(grant)
    portal = make_staff("holder-portal", client=client_org)
    portal.user_permissions.add(grant)
    superuser = make_staff("holder-super", is_superuser=True)
    # A grant opens nothing without a laboratory role.
    make_staff("holder-roleless").user_permissions.add(grant)
    assert patient_capability_holders() == 3
    assert not has_capability(superuser, "view_patient_information")
    assert not has_capability(portal, "view_patient_information")
    assert not has_capability(inactive, "view_patient_information")
    assert fact("patient-capability").value == "3 active staff accounts"


def test_patient_capability_value_is_singular_for_one(make_staff, grant):
    make_staff("holder-only", "histotechnologist").user_permissions.add(grant)
    assert fact("patient-capability").value == "1 active staff account"


def test_the_admin_role_does_not_hold_the_patient_capability(make_staff):
    make_staff("holder-admin", "admin")
    assert patient_capability_holders() == 0
    assert fact("patient-capability").value == "0 active staff accounts"


def test_patient_fields_count_the_marked_fields(db):
    # The patients app marks the patient's names, date of birth, address and phone, an
    # identifier's value and matching key, and the same details of a correction (patients.apps):
    # each counted once for each kind of record that holds it.
    from django.apps import apps

    from patients.models import PATIENT_FIELDS

    pairs = {
        (model._meta.label_lower, field)
        for model in apps.get_models()
        for field in patient_information.fields_of(model)
    }
    assert patient_information.fields_of("cases.case") == {"age_value", "age_unit"}
    assert patient_information.fields_of("cases.part") == {"container_label"}
    # What a case correction replaced: a container label and a clinical age (cases.apps).
    assert patient_information.fields_of("cases.casecorrection") == {
        "previous_container_label",
        "previous_age_value",
        "previous_age_unit",
    }
    # A signed report version's content and its PDF hold the patient's identity (reports.apps).
    assert patient_information.fields_of("reports.reportversion") == {"content"}
    assert patient_information.fields_of("reports.reportfile") == {"pdf"}
    # A proposed correction can contain new identifying values before it is signed.
    assert patient_information.fields_of("reports.amendmentrevision") == {"amendment_values"}
    assert patient_information.fields_of("referrals.source") == {"report_number"}
    assert patient_information.fields_of("consultations.receiptrevision") == {
        "designation",
        "marking",
        "description",
    }
    # Member numbers, subscriber details and the authorization reference of a case's coverage
    # (billing.apps).
    assert patient_information.fields_of("billing.billingdetails") == {
        "member_number",
        "subscriber_name",
        "subscriber_relationship",
        "secondary_member_number",
        "secondary_subscriber_name",
        "secondary_subscriber_relationship",
        "authorization_reference",
    }
    # An order a client submitted in the portal names its patient (portal_orders.apps).
    assert patient_information.fields_of("portal_orders.portalorder") == {
        "family_name",
        "given_names",
        "birth_date",
        "patient_identifier",
    }
    marked = 2 * len(PATIENT_FIELDS) + 26
    assert len(pairs) == len(patient_information.marked_pairs()) == marked
    assert fact("patient-fields").value == f"{marked} fields"
    # A field of the same name on another record kind is another field.
    with patient_information.marked("example.person", "family_name"):
        assert fact("patient-fields").value == f"{marked + 1} fields"
    assert fact("patient-fields").value == f"{marked} fields"


def test_the_reveal_confirmation_fact_follows_the_rule(db):
    from core.models import RevealConfirmationRule

    stated = fact("patient-reveal-confirmation")
    assert stated.value == "Not asked" and stated.source == "reveal-confirmation"
    assert stated.source_label == "Revealing patient information, above"
    assert "nothing more than the permission" in stated.note
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    stated = fact("patient-reveal-confirmation")
    assert stated.value == "Asked once in each session"
    assert "Staff confirm it is them before the first reveal" in stated.note


def test_typing_and_access_changes_facts_name_patient_information(db):
    stated = fact("kept-typing")
    assert "fields that hold patient information are not kept" in stated.note
    stated = fact("confirm-before-changes")
    assert "the confirmation before revealing patient information" in stated.note


# the claims about sessions, against the real middleware


@pytest.fixture
def signed_in(make_staff):
    def make(user):
        browser = BrowserClient()
        browser.force_login(user)
        assert browser.get("/").status_code == 200
        return browser

    return make


def is_signed_out(browser):
    response = browser.get("/")
    return response.status_code == 302 and "login" in response["Location"]


def test_the_page_states_what_the_sessions_tests_below_prove():
    stated = fact("deactivation")
    assert stated.value == "Ends its sessions at once" and "stay ended" in stated.note
    stated = fact("new-password")
    assert stated.value == "Ends the account's other sessions at once"
    assert "stays signed in where they changed it" in stated.note
    assert fact("page-storage").value == "None"


def test_a_deactivated_account_is_refused_at_its_next_request(make_staff, signed_in):
    user = make_staff("session-inactive", "admin")
    browser = signed_in(user)
    other = signed_in(user)
    user.is_active = False
    user.save()
    assert is_signed_out(browser)
    assert is_signed_out(other)
    # Made active again, the account's earlier sessions stay ended.
    user.is_active = True
    user.save()
    assert is_signed_out(browser)
    assert is_signed_out(other)


def test_a_new_password_signs_out_every_existing_session(make_staff, signed_in):
    user = make_staff("session-password", "admin")
    first, second = signed_in(user), signed_in(user)
    user.set_password(NEW_PASSWORD)
    user.save()
    assert is_signed_out(first)
    assert is_signed_out(second)


def test_changing_a_password_on_the_account_page_keeps_only_that_session(make_staff, signed_in):
    assert account_settings.LOGOUT_ON_PASSWORD_CHANGE is False
    user = make_staff("session-self-change", "admin")
    changer, other = signed_in(user), signed_in(user)
    response = changer.post(
        reverse("account_change_password"),
        {"oldpassword": PASSWORD, "password1": NEW_PASSWORD, "password2": NEW_PASSWORD},
    )
    assert response.status_code == 302, (
        getattr(response, "context", None) and response.context["form"].errors
    )
    user.refresh_from_db()
    assert user.check_password(NEW_PASSWORD)
    assert changer.get("/").status_code == 200
    assert is_signed_out(other)


@pytest.mark.parametrize(
    ("module", "pinned"),
    [("config.settings", "RELEASE_SETTINGS_SHA256"), ("config.logging", "RELEASE_LOGGING_SHA256")],
)
def test_the_release_configuration_files_are_pinned(module, pinned):
    """The facts describe this release's config/settings.py and config/logging.py. Whoever
    changes either checks each fact in core/security_settings.py against the change (RELEASE,
    the notes) and then sets the pinned digest to the value printed here."""
    from core import security_settings

    digest = security_settings.module_digest(module)
    assert digest == getattr(security_settings, pinned), (
        f"{module} changed: check the Security settings facts against it, then set "
        f"core.security_settings.{pinned} = {digest!r}"
    )
