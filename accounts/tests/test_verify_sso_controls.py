"""Independent checks for the SSO fix round. All provider I/O is synthetic."""

import io
import multiprocessing
import socket
import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def _claim_in_app(db_name, state, ready, outcomes):
    import django
    from django.conf import settings

    # The parent passes the active pytest database, including any worker suffix.
    assert db_name.startswith("test_")
    settings.DATABASES["default"]["NAME"] = db_name
    django.setup()
    from django.core.cache import caches
    from django.db import connection, connections

    from accounts.single_sign_on import claim
    from core.cache import SharedCache

    try:
        assert isinstance(caches["default"], SharedCache)
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database(), pg_backend_pid()")
            actual_database, backend_pid = cursor.fetchone()
        assert actual_database == db_name

        # The release DatabaseCache has looked up the absent key in each process.
        # Release both inserts together so the table must actually arbitrate the claim.
        def before_claim_insert(execute, sql, params, many, context):
            if "pathology_lims_cache" in sql and sql.startswith("INSERT"):
                ready.wait(timeout=30)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(before_claim_insert):
            won = claim({"state": state})
        outcomes.put((backend_pid, won))
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
def test_two_application_processes_share_one_claim():
    from django.db import connection

    ctx = multiprocessing.get_context("spawn")
    ready, outcomes = ctx.Barrier(2), ctx.Queue()
    state = uuid.uuid4().hex
    workers = [
        ctx.Process(
            target=_claim_in_app,
            args=(connection.settings_dict["NAME"], state, ready, outcomes),
        )
        for _ in range(2)
    ]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(40)
            assert worker.exitcode == 0
        results = [outcomes.get(timeout=5) for _ in workers]
        assert len({pid for pid, _ in results}) == 2
        assert sorted(won for _, won in results) == [False, True]
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join()
        outcomes.close()


@pytest.mark.django_db
@pytest.mark.parametrize("unavailable_operation", ["SELECT COUNT", "INSERT"])
def test_claim_cache_unavailable_gives_an_ordinary_refusal(
    client, settings, monkeypatch, provider, staff, unavailable_operation
):
    from django.contrib.messages import get_messages
    from django.db import OperationalError, connection
    from django.urls import reverse

    from accounts import single_sign_on as sso
    from accounts.models import AccountSession, SingleSignOnLink

    from .conftest import SSO_SUBJECT
    from .test_single_sign_on import at_provider, local, start

    settings.DEBUG = False
    SingleSignOnLink.objects.create(user=staff, issuer=provider.issuer, subject=SSO_SUBJECT)
    callback = local(at_provider(start(client)))
    assert sso.PENDING_KEY in client.session
    exchange = Mock(side_effect=AssertionError("No exchange during cache outage"))
    monkeypatch.setattr(sso, "identity", exchange)
    cache_failures = []

    def cache_table_unavailable(execute, sql, params, many, context):
        if "pathology_lims_cache" in sql and sql.startswith(unavailable_operation):
            cache_failures.append(True)
            raise OperationalError("Synthetic cache unavailable")
        return execute(sql, params, many, context)

    client.raise_request_exception = False
    with connection.execute_wrapper(cache_table_unavailable):
        response = client.get(callback, secure=True)
    assert cache_failures
    exchange.assert_not_called()
    assert "_auth_user_id" not in client.session
    assert not AccountSession.objects.exists()
    assert response.status_code == 302
    assert response["Location"] == reverse("account_login")
    assert list(get_messages(response.wsgi_request))
    assert sso.PENDING_KEY not in client.session


def test_issuer_rejects_unencoded_brackets_in_a_path():
    from .test_review_sso_deployment import OIDC_SETTINGS, read_startup

    base = "https://identity.example.invalid/"
    encoded = read_startup(
        "SINGLE_SIGN_ON", oidc={**OIDC_SETTINGS, "OIDC_ISSUER": base + "lab%5Bwest%5D"}
    )
    assert encoded.returncode == 0
    raw = read_startup("SINGLE_SIGN_ON", oidc={**OIDC_SETTINGS, "OIDC_ISSUER": base + "lab[west]"})
    assert raw.returncode != 0, raw.stdout
    assert "RuntimeError: OIDC_ISSUER" in raw.stderr


@pytest.mark.parametrize("debug", [False, True])
def test_https_issuer_keeps_https_on_allowed_loopback(settings, debug):
    from accounts import single_sign_on as sso

    settings.DEBUG = debug
    settings.OIDC_ISSUER = "https://identity.example.invalid"
    settings.OIDC_ENDPOINT_HOSTS = ["127.0.0.1"]
    assert sso.endpoint_allowed("https://127.0.0.1/keys")
    assert not sso.endpoint_allowed("http://127.0.0.1/keys")
    settings.OIDC_ISSUER = "http://127.0.0.1/realm"
    assert sso.endpoint_allowed("http://127.0.0.1/token") is debug


@pytest.mark.parametrize("size,accepted", [(1024 * 1024, True), (1024 * 1024 + 1, False)])
def test_body_limit_without_a_declared_length(size, accepted):
    import requests

    from accounts import single_sign_on as sso

    data = b"a" * size
    stream = io.BytesIO(data)

    def read1(n, **kwargs):
        return stream.read(n)

    response = SimpleNamespace(raw=SimpleNamespace(read1=read1), headers={})
    deadline = sso.time.monotonic() + 10
    if accepted:
        assert sso._read_body(response, deadline) == data
    else:
        with pytest.raises(requests.ConnectionError):
            sso._read_body(response, deadline)


def test_discovery_times_out_waiting_for_tls(settings, monkeypatch):
    # Ruled (SSO-16): lookup and connect finish immediately here. The local server never answers
    # the TLS handshake, which gets up to ten seconds.
    import time

    from accounts import single_sign_on as sso

    settings.OIDC_ISSUER = "https://identity.example.invalid"
    settings.OIDC_CLIENT_ID = "synthetic-client"
    settings.SINGLE_SIGN_ON = True
    settings.OIDC_CLIENT_SECRET = "test-setting"
    silent = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    silent.bind(("127.0.0.1", 0))
    silent.listen(1)
    port = silent.getsockname()[1]
    connecting = []

    def local_resolver(*args, **kwargs):
        connecting.append(time.monotonic())
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))]

    monkeypatch.setattr(socket, "getaddrinfo", local_resolver)
    sso.reset()
    try:
        with pytest.raises(sso.ProviderUnavailable):
            sso.client()
        assert connecting
        # Allow two seconds for scheduling.
        assert time.monotonic() - connecting[0] <= settings.OIDC_TIMEOUT_SECONDS + 2
    finally:
        silent.close()
        sso.reset()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "subject,accepted", [("a", True), ("a" * 255, True), ("a" * 256, False), ("cèdre", False)]
)
def test_subject_boundaries_agree_with_postgresql(staff, subject, accepted):
    from django.db import DataError, IntegrityError, transaction

    from accounts import single_sign_on as sso
    from accounts.models import SingleSignOnLink

    assert sso.valid_subject(subject) is accepted
    fields = {"user": staff, "issuer": "https://identity.example.invalid", "subject": subject}
    if accepted:
        assert SingleSignOnLink.objects.create(**fields).subject == subject
    else:
        with pytest.raises((DataError, IntegrityError)), transaction.atomic():
            SingleSignOnLink.objects.create(**fields)


@pytest.mark.django_db
@pytest.mark.confirmation
def test_stale_unlink_leaves_no_link_request_pending_in_the_owners_browser(
    client, provider, staff, make_user
):
    from django.urls import reverse

    from accounts import single_sign_on as sso

    from .conftest import PASSWORD
    from .test_review_sso_ownership import old_link
    from .test_single_sign_on import password_sign_in

    page = reverse("account-single-sign-on")
    link = old_link(staff, provider)
    password_sign_in(client, staff)
    drawn = client.get(page).context["form"]["drawn"].value()
    admin = make_user("cedar-admin", is_superuser=True, is_staff=True)
    sso.unlink_by_administrator(
        actor=admin, account_id=staff.pk, drawn=link.pk, reason="Identity retired."
    )

    # In another tab the owner reaches Continue with a new link request.
    fresh = client.post(page, {"confirm_password": PASSWORD})
    assert fresh.status_code == 302
    assert sso.PENDING_KEY in client.session
    first_request = client.session[sso.PENDING_KEY]["state"]
    discoveries = provider.discovery_requests
    # The owner now submits the original Unlink form. No provider callback is made.
    stale = client.post(page, {"drawn": drawn, "confirm_password": PASSWORD})
    assert stale.status_code == 200
    assert sso.UNLINK_ENDED in stale.content.decode()
    assert provider.discovery_requests == discoveries
    pending = client.session.get(sso.PENDING_KEY, {})
    has_pending, same_request = bool(pending), pending.get("state") == first_request
    assert (has_pending, same_request) == (False, False)


@pytest.mark.django_db
@pytest.mark.parametrize(("path", "step"), [("token", "token"), ("jwks", "keys")])
def test_connection_outage_waits_thirty_seconds_before_retry(
    client, staff, provider, settings, monkeypatch, caplog, path, step
):
    import requests
    from django.contrib.messages import get_messages
    from django.urls import reverse

    from accounts import single_sign_on as sso

    from .test_review_sso_protocol import ISSUER, Transport, open_link, try_sign_in

    provider.issuer = settings.OIDC_ISSUER = ISSUER
    recorder = Transport(provider)
    clock = [1000.0]
    attempts = []
    monkeypatch.setattr(sso, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def send(session, request, **kwargs):
        if request.url == f"{ISSUER}/{path}":
            attempts.append(clock[0])
            if len(attempts) == 1:
                raise requests.ConnectionError("Synthetic service interruption")
        return recorder.send(request, **kwargs)

    monkeypatch.setattr(requests.Session, "send", send)
    open_link(staff)
    outage = try_sign_in(client, recorder)
    assert outage.url == reverse("account_login")
    assert sso.UNAVAILABLE in [str(m) for m in get_messages(outage.wsgi_request)]
    assert f"signin.sso_unavailable step={step}" in [r.getMessage() for r in caplog.records]
    clock[0] += 29
    assert try_sign_in(client, recorder).url == reverse("account_login")
    assert attempts == [1000.0]
    clock[0] += 1
    assert try_sign_in(client, recorder).url == reverse("dashboard")
    assert attempts == [1000.0, 1030.0]
