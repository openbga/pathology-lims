"""Independent coverage of the settings, migrations and release paths for staff single sign-on."""

import json
import os
import subprocess
import sys
import tomllib
from importlib.metadata import version
from io import StringIO

import pytest
import yaml
from django.apps import apps
from django.conf import settings as project_settings
from django.contrib.auth.management import create_permissions
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection, transaction
from django.db.migrations import AlterField
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.db.models.functions import Now
from django.urls import reverse
from django.utils import timezone
from packaging.requirements import Requirement

from accounts.models import AccountSession, SignInEvent, SingleSignOnLink, User
from core.audit import record_event
from core.models import AuditEvent

from .conftest import PASSWORD
from .oidc_provider import CLIENT_ID, CLIENT_SECRET

ISSUER = "https://identity.example.invalid/tenant"
OIDC_SETTINGS = {
    "OIDC_ISSUER": ISSUER,
    "OIDC_CLIENT_ID": CLIENT_ID,
    "OIDC_CLIENT_SECRET": CLIENT_SECRET,
}
ROOT = project_settings.BASE_DIR
BEFORE_SSO = ("accounts", "0009_authorize_disposal")
WITH_SSO = ("accounts", "0010_single_sign_on")


def run_django(*argv, oidc, debug=False):
    """Start Django with the supplied OIDC values and an isolated deployment environment."""
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "SECRET_KEY": "review-" + "0123456789abcdefghijklmnopqrstuvwxyz" * 2,
        "DATABASE_URL": "postgresql:///test_pathlims_review_sso_deploy",
        "DEBUG": str(debug).lower(),
        "ALLOWED_HOSTS": "lims.example.invalid",
        **oidc,
    }
    return subprocess.run(
        [sys.executable, *argv],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def read_startup(*names, oidc, debug=False):
    return run_django(
        "-c",
        "import django, json, sys; "
        "from django.conf import settings; "
        "django.setup(); "
        "print(json.dumps({name: getattr(settings, name) for name in sys.argv[1:]}))",
        *names,
        oidc=oidc,
        debug=debug,
    )


@pytest.mark.parametrize("oidc", [{}, OIDC_SETTINGS], ids=["disabled", "enabled"])
def test_process_startup_sets_documented_oidc_defaults(oidc):
    defaults = {
        "SINGLE_SIGN_ON": bool(oidc),
        "OIDC_PROVIDER_NAME": "single sign-on",
        "OIDC_SCOPES": ["openid", "profile", "email"],
        "OIDC_TOKEN_AUTH_METHOD": "client_secret_basic",
        "OIDC_PROMPT": "login",
        "OIDC_ENDPOINT_HOSTS": [],
        "OIDC_SECOND_FACTOR_AT_PROVIDER": False,
        "OIDC_TIMEOUT_SECONDS": 10,
    }
    result = read_startup(*defaults, oidc=oidc)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == defaults


@pytest.mark.parametrize(
    "present",
    [
        ("OIDC_ISSUER",),
        ("OIDC_CLIENT_ID",),
        ("OIDC_CLIENT_SECRET",),
        ("OIDC_ISSUER", "OIDC_CLIENT_ID"),
        ("OIDC_ISSUER", "OIDC_CLIENT_SECRET"),
        ("OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET"),
    ],
)
def test_every_partial_oidc_configuration_refuses_process_startup(present):
    result = read_startup("SINGLE_SIGN_ON", oidc={key: OIDC_SETTINGS[key] for key in present})
    assert result.returncode != 0
    assert (
        "RuntimeError: Single sign-on needs OIDC_ISSUER, OIDC_CLIENT_ID and OIDC_CLIENT_SECRET."
        in result.stderr
    )
    assert CLIENT_SECRET not in result.stderr


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        pytest.param("OIDC_ISSUER", "http://identity.example.invalid", id="plain-http"),
        pytest.param("OIDC_ISSUER", ISSUER + "?", id="query-delimiter"),
        pytest.param("OIDC_ISSUER", ISSUER + "#", id="fragment-delimiter"),
        pytest.param("OIDC_ISSUER", ISSUER + "/" + "r" * 256, id="issuer-too-long"),
        pytest.param(
            "OIDC_ISSUER", "https://identity host.example.invalid/tenant", id="space-in-host"
        ),
        pytest.param(
            "OIDC_ISSUER", "https://identity.example.invalid/tenant name", id="space-in-path"
        ),
        pytest.param("OIDC_SCOPES", "profile email", id="no-openid"),
        pytest.param("OIDC_PROMPT", "none", id="unsupported-prompt"),
        pytest.param("OIDC_TOKEN_AUTH_METHOD", "client_secret_jwt", id="unsupported-auth-method"),
        pytest.param("OIDC_ENDPOINT_HOSTS", "tokens.example.invalid:443", id="host-with-port"),
    ],
)
def test_invalid_oidc_values_refuse_process_startup(setting, value):
    result = read_startup("SINGLE_SIGN_ON", oidc={**OIDC_SETTINGS, setting: value})
    assert result.returncode != 0, result.stdout
    assert f"RuntimeError: {setting}" in result.stderr
    assert CLIENT_SECRET not in result.stderr


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])
def test_production_startup_refuses_http_loopback_issuer(host):
    oidc = {**OIDC_SETTINGS, "OIDC_ISSUER": f"http://{host}:8000/realm"}
    result = read_startup("SINGLE_SIGN_ON", oidc=oidc)
    assert result.returncode != 0, result.stdout
    assert "RuntimeError: OIDC_ISSUER" in result.stderr


def test_local_debug_startup_accepts_loopback_and_documented_optional_values():
    expected = {
        "OIDC_ISSUER": "http://127.0.0.1:8000/realm",
        "OIDC_PROVIDER_NAME": "Example Identity",
        "OIDC_SCOPES": ["openid", "profile"],
        "OIDC_TOKEN_AUTH_METHOD": "client_secret_post",
        "OIDC_PROMPT": "",
        "OIDC_ENDPOINT_HOSTS": ["tokens.example.invalid", "keys.example.invalid"],
        "OIDC_SECOND_FACTOR_AT_PROVIDER": True,
    }
    result = read_startup(
        *expected,
        debug=True,
        oidc={
            **OIDC_SETTINGS,
            "OIDC_ISSUER": expected["OIDC_ISSUER"],
            "OIDC_PROVIDER_NAME": " Example Identity ",
            "OIDC_SCOPES": "openid  profile",
            "OIDC_TOKEN_AUTH_METHOD": "client_secret_post",
            "OIDC_PROMPT": "",
            "OIDC_ENDPOINT_HOSTS": " TOKENS.example.invalid, ,KEYS.example.invalid ",
            "OIDC_SECOND_FACTOR_AT_PROVIDER": " true ",
        },
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected


def test_live_and_demo_blueprints_keep_sso_optional():
    web = yaml.safe_load((ROOT / "render.yaml").read_text())["services"][0]
    demo = yaml.safe_load((ROOT / "render.demo.yaml").read_text())["services"][0]
    assert web["preDeployCommand"] == "python manage.py migrate --noinput"
    assert demo["dockerCommand"] == "python manage.py reset_demo --noinput --announce-accounts"
    web_settings = {entry["key"]: entry for entry in web["envVars"]}
    demo_settings = {entry["key"]: entry for entry in demo["envVars"]}
    for blueprint in (web_settings, demo_settings):
        assert not any(name.startswith("OIDC_") for name in blueprint)
    assert "ALLOW_DEMO_RESET" not in web_settings
    assert demo_settings["ALLOW_DEMO_RESET"]["value"] == "true"


def test_production_django_checks_have_no_oidc_regression():
    unchecked = run_django("manage.py", "check", "--deploy", oidc={})
    configured = run_django("manage.py", "check", "--deploy", oidc=OIDC_SETTINGS)
    for result in (unchecked, configured):
        assert result.returncode == 0, result.stderr
        assert CLIENT_SECRET not in result.stdout + result.stderr
    assert configured.stdout == unchecked.stdout
    assert configured.stderr == unchecked.stderr


def test_oidc_packages_are_installed_from_the_runtime_lock():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    requirements = {item.name: item for item in map(Requirement, project["dependencies"])}
    packages = {item["name"]: item for item in lock["package"]}
    runtime = {item["name"] for item in packages[project["name"]]["dependencies"]}
    for name in ("authlib", "requests"):
        assert name in runtime
        locked_version = packages[name]["version"]
        assert locked_version in requirements[name].specifier
        assert version(name) == locked_version
        assert packages[name]["wheels"]


@pytest.fixture
def disabled_sso(settings):
    settings.SINGLE_SIGN_ON = False
    for name in OIDC_SETTINGS:
        setattr(settings, name, "")


@pytest.mark.django_db
def test_disabled_user_routes_and_login_leave_password_sign_in_available(
    disabled_sso, client, staff
):
    sign_in = reverse("account_login")
    response = client.get(sign_in)
    assert response.status_code == 200
    assert reverse("account-sso-start") not in response.content.decode()
    routes = [
        reverse("account-sso-start"),
        reverse("account-sso-callback"),
        reverse("account-single-sign-on"),
    ]
    for route in routes:
        assert client.get(route).status_code == 404
        assert client.post(route).status_code == 404
    response = client.post(sign_in, {"login": staff.username, "password": PASSWORD})
    assert response.status_code == 302
    assert client.session.get("_auth_user_id") == str(staff.pk)
    assert AccountSession.objects.get(user=staff).factor == "password"
    for route in routes:
        assert client.get(route).status_code == 404
        assert client.post(route).status_code == 404
    dashboard = client.get(reverse("dashboard"))
    assert dashboard.status_code == 200
    assert reverse("account-single-sign-on") not in dashboard.content.decode()


@pytest.mark.django_db
def test_disabled_admin_sso_address_is_not_found_before_login(disabled_sso, client):
    response = client.get(reverse("admin:accounts_user_single_sign_on", args=[1]))
    assert response.status_code == 404, response.headers.get("Location")


@pytest.mark.django_db
@pytest.mark.parametrize("route", ["account-sso-start", "account-sso-callback"])
def test_disabled_sso_address_is_not_found_for_a_shared_demo_account(
    disabled_sso, client, make_user, route
):
    demo = make_user("demo-sso-review", "histotechnologist", credentials_locked=True)
    client.force_login(demo)
    response = client.get(reverse(route))
    assert response.status_code == 404, response.headers.get("Location")


@pytest.mark.django_db
def test_disabled_admin_route_and_field_leave_an_existing_link_untouched(
    disabled_sso, client, staff, make_user
):
    admin = make_user("sso-review-admin", "admin", is_staff=True, is_superuser=True)
    link = SingleSignOnLink.objects.create(user=staff, issuer=ISSUER, subject="retained")
    client.force_login(admin)
    page = client.get(reverse("admin:accounts_user_change", args=[staff.pk]))
    assert page.status_code == 200
    assert "field-single_sign_on" not in page.content.decode()
    route = reverse("admin:accounts_user_single_sign_on", args=[staff.pk])
    assert client.get(route).status_code == 404
    assert client.post(route, {"drawn": link.pk, "reason": "Review fixture"}).status_code == 404
    link.refresh_from_db()
    assert link.unlinked_at is None
    assert not AuditEvent.objects.filter(action__startswith="account.single_sign_on_").exists()

    security = client.get(reverse("security-settings"))
    assert security.status_code == 200
    (fact,) = [
        fact
        for group in security.context["groups"]
        for fact in group.facts
        if fact.key == "single-sign-on"
    ]
    assert fact.value == "Not configured"


@pytest.mark.django_db
def test_configured_security_settings_shows_the_provider_without_its_client_secret(
    settings, client, staff, make_user
):
    settings.SINGLE_SIGN_ON = True
    settings.OIDC_PROVIDER_NAME = "Example Identity"
    for name, value in OIDC_SETTINGS.items():
        setattr(settings, name, value)
    admin = make_user("sso-review-admin", "admin", is_staff=True, is_superuser=True)
    SingleSignOnLink.objects.create(user=staff, issuer=ISSUER, subject="active")
    client.force_login(admin)

    page = client.get(reverse("security-settings"))
    assert page.status_code == 200
    content = page.content.decode()
    assert "On: Example Identity" in content
    assert ISSUER in content
    assert "1 account is linked now" in content
    assert CLIENT_SECRET not in content


@pytest.mark.django_db(transaction=True)
def test_nonempty_account_database_upgrades_without_changing_password_history():
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([BEFORE_SSO])
        previous = executor.loader.project_state([BEFORE_SSO]).apps
        previous_user = previous.get_model("accounts", "User")
        previous_session = previous.get_model("accounts", "AccountSession")
        user = previous_user.objects.create_user(
            username="sso-migration-review", email="sso@example.invalid", password=PASSWORD
        )
        sign_in = previous_session.objects.create(user_id=user.pk, factor="password_totp")
        actor = User.objects.get(pk=user.pk)
        with transaction.atomic():
            audit = record_event(actor=actor, action="setup.account_created", obj=actor)
        before = list(SignInEvent.objects.filter(user_id=user.pk).values())
        assert len(before) == 1
        assert before[0]["kind"] == "signed_in"

        MigrationExecutor(connection).migrate(latest)
        assert User.objects.get(pk=user.pk, username=user.username).check_password(PASSWORD)
        assert AuditEvent.objects.filter(pk=audit.pk).exists()
        assert AccountSession.objects.get(pk=sign_in.pk).factor == "password_totp"
        assert list(SignInEvent.objects.filter(user_id=user.pk).values()) == before
        assert not SingleSignOnLink.objects.exists()

        # The previous app may still be writing sign-in sessions during the rollout.
        legacy = previous_session.objects.create(user_id=user.pk, factor="password")
        legacy_event = SignInEvent.objects.get(session=legacy.pk)
        assert legacy_event.factor == "password"
        assert legacy_event.kind == "signed_in"

        # The upgraded table's original trigger records the new factor and refusal reason.
        refused = AccountSession.objects.create(
            user_id=user.pk,
            factor="sso_provider",
            ended_at=timezone.now(),
            ending="sso_refused",
        )
        new_event = SignInEvent.objects.get(session=refused.pk)
        assert (new_event.kind, new_event.factor, new_event.ending) == (
            "refused",
            "sso_provider",
            "sso_refused",
        )
    finally:
        MigrationExecutor(connection).migrate(latest)


@pytest.mark.django_db
def test_applied_migration_records_all_new_session_and_history_choices():
    current = MigrationExecutor(connection).loader.project_state([WITH_SSO]).apps
    for name in ("AccountSession", "SignInEvent"):
        model = current.get_model("accounts", name)
        factors = dict(model._meta.get_field("factor").choices)
        endings = dict(model._meta.get_field("ending").choices)
        assert factors["password"] == "Password"
        assert factors["sso"] == "Single sign-on"
        assert factors["sso_totp"] == "Single sign-on and authenticator app"
        assert factors["sso_recovery"] == "Single sign-on and recovery code"
        assert factors["sso_provider"] == "Single sign-on with the provider's second factor"
        assert endings["sso_refused"] == "Single sign-on not accepted for the account"


@pytest.mark.django_db
def test_session_and_history_choice_changes_generate_no_sql():
    loader = MigrationExecutor(connection).loader
    state = loader.project_state([WITH_SSO], at_end=False)
    migration = loader.get_migration(*WITH_SSO)
    fields = set()
    with connection.schema_editor(collect_sql=True, atomic=False) as schema:
        for operation in migration.operations:
            if isinstance(operation, AlterField):
                changed = state.clone()
                operation.state_forwards("accounts", changed)
                operation.database_forwards("accounts", schema, state, changed)
                operation.database_backwards("accounts", schema, changed, state)
                fields.add((operation.model_name, operation.name))
                state = changed

    assert fields == {
        ("accountsession", "factor"),
        ("accountsession", "ending"),
        ("signinevent", "factor"),
        ("signinevent", "ending"),
    }
    assert schema.collected_sql == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kept", ["link", "audit-only"])
def test_rollback_guard_preserves_migration_and_evidence_with_a_link_or_only_history(staff, kept):
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    records = SingleSignOnLink.objects.all()
    history = AuditEvent.objects.filter(action="account.single_sign_on_unlinked")
    if kept == "link":
        # Ruled (SSO-15): the end is written with the database's clock, as the start is.
        SingleSignOnLink.objects.create(
            user=staff, issuer=ISSUER, subject="expired", unlinked_at=Now()
        )
    else:
        with transaction.atomic():
            record_event(
                actor=staff,
                obj=staff,
                action="account.single_sign_on_unlinked",
                after={"link": 1},
                reason="Synthetic previously ended link",
            )
    evidence = list(records.values()), list(history.values())
    try:
        with pytest.raises(
            DatabaseError, match=r"0010_single_sign_on cannot be unapplied"
        ) as error:
            executor.migrate([BEFORE_SSO])
        assert "manage.py migrate" in str(error.value)
        assert WITH_SSO in MigrationRecorder(connection).applied_migrations()
        assert "accounts_singlesignonlink" in connection.introspection.table_names()
        assert (list(records.values()), list(history.values())) == evidence
    finally:
        MigrationExecutor(connection).migrate(latest)


@pytest.mark.django_db(transaction=True)
def test_demo_reset_checks_sso_migration_and_reseeds_without_a_provider(disabled_sso, monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "a-long-unique-passphrase-93")
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "Synthetic-private-fixture-7713")
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    options = {"announce_accounts": True, "stdout": StringIO(), "verbosity": 0}
    call_command("seed_demo", **options)
    try:
        executor.migrate([BEFORE_SSO])
        with pytest.raises(CommandError, match="migrations the database lacks"):
            call_command("reset_demo", interactive=False, **options)
        assert User.objects.filter(
            username="demo_histotechnologist", credentials_locked=True
        ).exists()
    finally:
        MigrationExecutor(connection).migrate(latest)
        # The migrate command does this after it runs; the executor alone does not.
        create_permissions(apps.get_app_config("accounts"), verbosity=0)

    admin = User.objects.get(username="demo_admin")
    SingleSignOnLink.objects.create(user=admin, issuer=ISSUER, subject="synthetic-demo-link")
    call_command("reset_demo", interactive=False, **options)
    assert User.objects.filter(username="demo_histotechnologist", credentials_locked=True).exists()
    assert User.objects.filter(username="demo_admin", credentials_locked=False).exists()
    assert not SingleSignOnLink.objects.exists()


@pytest.mark.django_db
def test_setup_lab_only_creates_the_local_administrator_when_oidc_is_configured(
    settings, monkeypatch
):
    settings.SINGLE_SIGN_ON = True
    for name, value in OIDC_SETTINGS.items():
        setattr(settings, name, value)
    monkeypatch.setenv("SETUP_ADMIN_PASSWORD", "a-long-unique-passphrase-93")
    call_command(
        "setup_lab",
        "--lab-name",
        "Example Reference Laboratory",
        "--admin-username",
        "sso-review-owner",
        "--admin-email",
        "owner@example.invalid",
        stdout=StringIO(),
    )
    (owner,) = User.objects.all()
    assert owner.is_staff and owner.is_superuser
    assert owner.check_password("a-long-unique-passphrase-93")
    assert list(owner.groups.values_list("name", flat=True)) == ["admin"]
    assert not SingleSignOnLink.objects.exists()
