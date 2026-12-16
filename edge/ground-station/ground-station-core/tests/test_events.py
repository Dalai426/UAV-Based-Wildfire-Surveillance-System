import json
from datetime import datetime, timedelta

import pytest

from app import main
from shared_test_helpers import T0, TEL, post


pytestmark = [pytest.mark.unit, pytest.mark.white_box]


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
    response = client.post(
        "/events",
        json={
            "detection_time": "2026-12-11T08:00:00",
            "confidence_percent": 90.0,
        },
    )
    assert response.status_code == 400
    assert not client.saved


@pytest.mark.parametrize("telemetry", [None, {**TEL, "lat": 0, "lon": 0}])
def test_no_usable_position_creates_no_event(client, monkeypatch, telemetry):
    monkeypatch.setattr(
        main.telemetry_state,
        "position_at",
        lambda timestamp: (telemetry, None),
    )
    response = post(client, T0)
    assert response.status_code == 409
    assert not client.saved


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
        lambda timestamp: (telemetry, distance_s),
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
    telemetry = {
        **TEL,
        "alt_rel_home_m": -0.3,
        "battery_pct": None,
        "vel_north_m_s": None,
        "vel_east_m_s": None,
    }
    monkeypatch.setattr(
        main.telemetry_state,
        "position_at",
        lambda timestamp: (telemetry, 0.1),
    )
    post(client, T0)
    drone = json.loads(client.saved[0]["cloud_payload_json"])["drone"]
    assert drone["altitude"] == 0.0
    assert drone["speed"] == 0.0
    assert drone["battery_status"] == "unknown"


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
