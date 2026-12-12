import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient


from app import main  
T0 = datetime(2026, 12, 11, 8, 0, 0, tzinfo=timezone.utc)
GOOD = {"lat": 55.767, "lon": 12.383, "vel_north_m_s": 3.0,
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
                        lambda ts: (GOOD, 0.1))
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


@pytest.mark.parametrize("telemetry", [None, {**GOOD, "lat": 0, "lon": 0}])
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
    tel = {**GOOD, "alt_rel_home_m": -0.3, "battery_pct": None,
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