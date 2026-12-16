import base64
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient


from app import main, telemetry

from app.telemetry import TelemetryState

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
    second = post(client, T0 + timedelta(seconds=5)).json()  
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


@pytest.mark.parametrize(
    "detection_offset,expected_latitude",
    [(0.2, 55.767), (0.6, 55.768)],
)
def test_position_at_returns_nearest_sample_before_or_after_detection(
    monkeypatch, detection_offset, expected_latitude
):
    arrival_times = iter((100.0, 100.8))
    monkeypatch.setattr(telemetry.time, "time", lambda: next(arrival_times))
    state = TelemetryState()
    state.update(lat=55.767, lon=12.383)
    state.update(lat=55.768, lon=12.384)

    sample, distance = state.position_at(100.0 + detection_offset)

    assert sample["lat"] == expected_latitude
    assert distance == pytest.approx(0.2)


def test_position_at_with_missing_history_returns_no_sample():
    sample, distance = TelemetryState().position_at(100.0)

    assert sample is None
    assert distance is None


@pytest.mark.parametrize(
    "detection_time,has_sample",
    [(102.0, True), (102.001, False)],
)
def test_position_at_enforces_two_second_limit(
    monkeypatch, detection_time, has_sample
):
    monkeypatch.setattr(telemetry.time, "time", lambda: 100.0)
    state = TelemetryState()
    state.update(lat=TEL["lat"], lon=TEL["lon"])

    sample, distance = state.position_at(detection_time)

    assert (sample is not None) is has_sample
    assert distance == pytest.approx(detection_time - 100.0)


@pytest.mark.parametrize(
    "distance_s,expected_status,expected_saved",
    [(2.0, 200, 1), (2.001, 409, 0)],
)
def test_detection_requires_telemetry_within_two_seconds(
    client, monkeypatch, distance_s, expected_status, expected_saved
):
    telemetry = TEL if distance_s <= main.STALE_AFTER_S else None
    monkeypatch.setattr(
        main.telemetry_state,
        "position_at",
        lambda ts: (telemetry, distance_s),
    )

    response = post(client, T0)

    assert response.status_code == expected_status
    assert len(client.saved) == expected_saved


def test_event_values_computed_from_telemetry(client):
    post(client, T0)
    payload = json.loads(client.saved[0]["cloud_payload_json"])
    assert payload["drone"]["speed"] == pytest.approx(5.0) 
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
    r = client.post("/auth/mediamtx", json={"ip": "10.0.0.5"})
    assert r.status_code == 401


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
    monkeypatch.setattr(
        main.telemetry_state,
        "signing_key",
        b"active-session-key",
    )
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


def test_stored_event_payload(client):
    post(client, T0)
    event = client.saved[0]
    assert event["event_id"] is not None
    payload = json.loads(event["cloud_payload_json"])
    assert payload["event_id"] == event["event_id"]
    assert datetime.fromisoformat(
        payload["detection_time"].replace("Z", "+00:00")
    ) == T0
    assert payload["confidence_percent"] == 90.0