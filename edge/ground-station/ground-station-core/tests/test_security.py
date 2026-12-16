import base64
import hashlib
import hmac
import ipaddress

import pytest

from app import main
from app.auth import authorize


pytestmark = [pytest.mark.unit, pytest.mark.security, pytest.mark.white_box]


@pytest.mark.parametrize(
    "ip,expected",
    [
        ("172.20.0.10", True),
        ("172.20.0.14", False),
        ("8.8.8.8", False),
        ("not-an-ip", False),
        ("", False),
    ],
)
def test_is_trusted_ip(ip, expected):
    assert main.is_trusted_ip(ip) is expected


def test_mediamtx_rejects_missing_credentials(client):
    response = client.post(
        "/auth/mediamtx",
        json={"ip": "10.0.0.5", "action": "publish", "path": main.STREAM_KEY},
    )
    assert response.status_code == 401


def test_handshake_init_rejects_invalid_certificate(client):
    response = client.post(
        "/sentinel/handshake/init",
        json={
            "drone_id": "test-drone",
            "nonce_drone": base64.b64encode(b"n" * 32).decode("ascii"),
            "drone_certificate": "not a PEM certificate",
        },
    )
    assert response.status_code == 401


def test_handshake_complete_rejects_unknown_handshake(client):
    response = client.post(
        "/sentinel/handshake/complete",
        json={
            "handshake_id": "unknown-handshake",
            "confirmation": base64.b64encode(b"invalid").decode("ascii"),
        },
    )
    assert response.status_code == 401


def test_revoke_rejects_invalid_session(client, monkeypatch):
    def reject_session(*args, **kwargs):
        raise ValueError("invalid session")

    monkeypatch.setattr(main, "authorize_session", reject_session)
    monkeypatch.setattr(main.telemetry_state, "signing_key", b"active-session-key")
    monkeypatch.setattr(
        main,
        "revoke_flight_session",
        lambda *args, **kwargs: pytest.fail("invalid session was revoked"),
    )

    response = client.post(
        "/revoke/session",
        json={
            "drone_id": "test-drone",
            "session": base64.b64encode(b"invalid").decode("ascii"),
        },
    )

    assert response.status_code == 401
    assert main.telemetry_state.signing_key == b"active-session-key"


# MediaMTX authentication with the credential derived from the session key
SESSION_KEY = b"k" * 32
DRONE = "test-drone"
CREDENTIAL = hmac.new(
    SESSION_KEY, authorize.MEDIA_PUBLISH_LABEL, hashlib.sha256
).hexdigest()


@pytest.fixture
def media_auth(client, monkeypatch):
    # One active session for DRONE, none for any other drone
    monkeypatch.setattr(
        authorize,
        "get_last_active_session",
        lambda drone_id: {"session_key": SESSION_KEY} if drone_id == DRONE else None,
    )

    def ask(ip="10.0.0.5", action="publish", path=None, user=DRONE, password=CREDENTIAL):
        return client.post(
            "/auth/mediamtx",
            json={
                "ip": ip,
                "action": action,
                "path": path or main.STREAM_KEY,
                "user": user,
                "password": password,
            },
        ).status_code

    return ask


def test_mediamtx_drone_publishes_with_credential(media_auth):
    assert media_auth() == 200


@pytest.mark.parametrize(
    "request_args",
    [
        {"password": "0" * 64},           # wrong credential
        {"user": "other-drone"},          # no active session
        {"password": SESSION_KEY.hex()},  # the raw session key
        {"action": "read"},               # drone may only publish
        {"path": "other-path"},           # only the stream path
    ],
    ids=["wrong-credential", "no-session", "raw-session-key", "drone-reads", "wrong-path"],
)
def test_mediamtx_rejects_drone(media_auth, request_args):
    assert media_auth(**request_args) == 401


@pytest.mark.parametrize("action,expected", [("read", 200), ("playback", 200), ("publish", 401)])
def test_mediamtx_trusted_service_actions(media_auth, action, expected):
    # Inference and Core only read and fetch recordings, never publish
    assert media_auth(ip="172.20.0.11", action=action, user=None, password=None) == expected


def test_mediamtx_host_not_trusted_by_default(media_auth):
    # Without MEDIAMTX_EXTRA_TRUSTED_IPS, this computer (Docker's gateway) may not watch
    assert media_auth(ip="172.20.0.1", action="read", user=None, password=None) == 401


@pytest.mark.parametrize("action,expected", [("read", 200), ("playback", 200), ("publish", 401)])
def test_mediamtx_demo_switch(media_auth, monkeypatch, action, expected):
    # With the demo switch on, this computer may watch, but never publish
    monkeypatch.setattr(
        main, "TRUSTED_NETS", main.TRUSTED_NETS + [ipaddress.ip_network("172.20.0.1")]
    )
    assert media_auth(ip="172.20.0.1", action=action, user=None, password=None) == expected
