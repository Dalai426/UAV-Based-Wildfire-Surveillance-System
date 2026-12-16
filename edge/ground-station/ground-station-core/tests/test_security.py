import base64

import pytest

from app import main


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
    response = client.post("/auth/mediamtx", json={"ip": "10.0.0.5"})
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


def test_mediamtx_rejects_invalid_session(client, monkeypatch):
    def reject_session(*args, **kwargs):
        raise ValueError("invalid session")

    monkeypatch.setattr(main, "authorize_session", reject_session)
    response = client.post(
        "/auth/mediamtx",
        json={
            "ip": "8.8.8.8",
            "user": "test-drone",
            "password": base64.b64encode(b"invalid").decode("ascii"),
        },
    )
    assert response.status_code == 401
