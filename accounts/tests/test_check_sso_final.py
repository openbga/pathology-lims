"""Check the socket timeouts for provider connections and reads on loopback."""

import socket
import ssl
import time

import pytest
import requests

from accounts import single_sign_on as sso


def test_late_connection_and_silent_tls_handshake_have_separate_timeouts(settings, monkeypatch):
    assert settings.OIDC_TIMEOUT_SECONDS == 10
    settings.OIDC_TIMEOUT_SECONDS = 1
    real_connect = socket.socket.connect
    real_handshake = ssl.SSLSocket.do_handshake
    connect_timeouts = []
    handshake_timeouts = []

    def late_connect(self, address):
        connect_timeouts.append(self.gettimeout())
        time.sleep(0.9)  # The connection succeeds late and the listener never speaks TLS.
        return real_connect(self, address)

    def handshake(self, *args, **kwargs):
        handshake_timeouts.append(self.gettimeout())
        return real_handshake(self, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", late_connect)
    monkeypatch.setattr(ssl.SSLSocket, "do_handshake", handshake)
    with socket.socket() as listener, sso._bounded(requests.Session()) as session:
        session.trust_env = False
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with pytest.raises(requests.exceptions.ReadTimeout):
            session.get(f"https://127.0.0.1:{listener.getsockname()[1]}/metadata")

    # Ruled (SSO-16): each address and the subsequent TLS handshake get their own timeout.
    assert connect_timeouts == [settings.OIDC_TIMEOUT_SECONDS]
    assert handshake_timeouts == [settings.OIDC_TIMEOUT_SECONDS]


def test_response_headers_and_body_reads_have_socket_timeouts(provider, settings, monkeypatch):
    # Ruled (SSO-16): observe each wait for data, including reads after the headers arrive.
    provider.metadata_override["padding"] = "x" * (128 * 1024)
    real_read = ssl.SSLSocket.read
    read_timeouts = []

    def read(self, *args, **kwargs):
        if not self.server_side:
            read_timeouts.append(self.gettimeout())
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(ssl.SSLSocket, "read", read)
    assert sso.client().server_metadata["issuer"] == provider.issuer
    assert len(read_timeouts) >= 3  # The body exceeds two 64 KiB reads.
    assert all(0 < timeout <= settings.OIDC_TIMEOUT_SECONDS for timeout in read_timeouts)
