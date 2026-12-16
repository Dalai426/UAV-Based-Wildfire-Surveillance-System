import hashlib
import hmac
import ipaddress
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient


from app import main  
from app.auth import authorize
T0 = datetime(2026, 12, 11, 8, 0, 0, tzinfo=timezone.utc)
TEL = {"lat": 55.767, "lon": 12.383, "vel_north_m_s": 3.0,
        "vel_east_m_s": 4.0, "battery_pct": 98.0, "alt_rel_home_m": 37.4}


@pytest.fixture
def client(monkeypatch):
    saved = []

    monkeypatch.setattr(main, "episode_event_id", None)
    monkeypatch.setattr(main, "episode_last_detection", None)
    monkeypatch.setattr(main, "insert_event", lambda **kw: saved.append(kw))
    monkeypatch.setattr(main, "insert_evidence", lambda req: None)

    async def no_fetch(req):
        pass

    monkeypatch.setattr(main, "fetch_evidence_later", no_fetch)
    monkeypatch.setattr(main.telemetry_state, "position_at",
                        lambda ts: (TEL, 0.1))
    c = TestClient(main.app)  
    c.saved = saved
    return c


def post(client, t):
    return client.post("/events", json={
        "detection_time": t.isoformat(), "confidence_percent": 90.0})


def test_detections_within_gap_share_one_event(client):
    first = post(client, T0).json()
    second = post(client, T0 + timedelta(seconds=5)).json()  # exactly the limit
    assert first["new_event"] is True
    assert second == {"event_id": first["event_id"], "new_event": False}
    assert len(client.saved) == 1


def test_detection_after_gap_starts_new_event(client):
    first = post(client, T0).json()
    second = post(client, T0 + timedelta(seconds=5.1)).json()
    assert second["new_event"] is True
    assert second["event_id"] != first["event_id"]


def test_naive_timestamp_rejected(client):
    r = client.post("/events", json={
        "detection_time": "2026-12-11T08:00:00", "confidence_percent": 90.0})
    assert r.status_code == 400 and not client.saved


@pytest.mark.parametrize("telemetry", [None, {**TEL, "lat": 0, "lon": 0}])
def test_no_usable_position_creates_no_event(client, monkeypatch, telemetry):
    monkeypatch.setattr(main.telemetry_state, "position_at",
                        lambda ts: (telemetry, None))
    r = post(client, T0)
    assert r.status_code == 409 and not client.saved


def test_event_values_computed_from_telemetry(client):
    post(client, T0)
    payload = json.loads(client.saved[0]["cloud_payload_json"])
    assert payload["drone"]["speed"] == pytest.approx(5.0)  # sqrt(3² + 4²)
    assert payload["drone"]["battery_status"] == "98%"
    assert payload["footage_duration"] == 10


def test_missing_values_use_safe_defaults(client, monkeypatch):
    tel = {**TEL, "alt_rel_home_m": -0.3, "battery_pct": None,
           "vel_north_m_s": None, "vel_east_m_s": None}
    monkeypatch.setattr(main.telemetry_state, "position_at",
                        lambda ts: (tel, 0.1))
    post(client, T0)
    drone = json.loads(client.saved[0]["cloud_payload_json"])["drone"]
    assert drone["altitude"] == 0.0
    assert drone["speed"] == 0.0
    assert drone["battery_status"] == "unknown"


@pytest.mark.parametrize("ip,expected", [
    ("172.20.0.10", True), ("172.20.0.14", False),
    ("8.8.8.8", False), ("not-an-ip", False), ("", False)])
def test_is_trusted_ip(ip, expected):
    assert main.is_trusted_ip(ip) is expected


def test_mediamtx_rejects_missing_credentials(client):
    # A real publish request, so only the missing credentials can be the reason for the 401
    r = client.post("/auth/mediamtx", json={
        "ip": "10.0.0.5", "action": "publish", "path": main.STREAM_KEY})
    assert r.status_code == 401


# MediaMTX authentication with the credential derived from the session key
SESSION_KEY = b"k" * 32
DRONE = "test-drone"
CREDENTIAL = hmac.new(SESSION_KEY, authorize.MEDIA_PUBLISH_LABEL,
                      hashlib.sha256).hexdigest()


@pytest.fixture
def media_auth(client, monkeypatch):
    # One active session for DRONE, none for any other drone
    monkeypatch.setattr(
        authorize, "get_last_active_session",
        lambda drone_id: {"session_key": SESSION_KEY} if drone_id == DRONE else None)

    def ask(ip="10.0.0.5", action="publish", path=None,
            user=DRONE, password=CREDENTIAL):
        return client.post("/auth/mediamtx", json={
            "ip": ip, "action": action, "path": path or main.STREAM_KEY,
            "user": user, "password": password}).status_code
    return ask


def test_mediamtx_drone_publishes_with_credential(media_auth):
    assert media_auth() == 200


@pytest.mark.parametrize("request_args", [
    {"password": "0" * 64},                                 # wrong credential
    {"user": "other-drone"},                                # no active session
    {"password": SESSION_KEY.hex()},                        # the raw session key
    {"action": "read"},                                     # drone may only publish
    {"path": "other-path"},                                 # only the stream path
], ids=["wrong-credential", "no-session", "raw-session-key", "drone-reads", "wrong-path"])
def test_mediamtx_rejects_drone(media_auth, request_args):
    assert media_auth(**request_args) == 401


@pytest.mark.parametrize("action,expected", [
    ("read", 200), ("playback", 200), ("publish", 401)])
def test_mediamtx_trusted_service_actions(media_auth, action, expected):
    # Inference and Core only read and fetch recordings, never publish
    assert media_auth(ip="172.20.0.11", action=action,
                      user=None, password=None) == expected

def test_mediamtx_host_not_trusted_by_default(media_auth):
    # Without MEDIAMTX_EXTRA_TRUSTED_IPS, this computer (Docker's gateway) may not watch
    assert media_auth(ip="172.20.0.1", action="read", user=None, password=None) == 401


@pytest.mark.parametrize("action,expected", [
    ("read", 200), ("playback", 200), ("publish", 401)])
def test_mediamtx_demo_switch(media_auth, monkeypatch, action, expected):
    # With the demo switch on, this computer may watch, but never publish
    monkeypatch.setattr(main, "TRUSTED_NETS",
                        main.TRUSTED_NETS + [ipaddress.ip_network("172.20.0.1")])
    assert media_auth(ip="172.20.0.1", action=action,
                      user=None, password=None) == expected
