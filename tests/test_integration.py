import hashlib
import json
import time

import pytest
import requests

from tests.shared import (
    CORE,
    EVIDENCE_DIR,
    GS_DIR,
    SITL_LAT,
    SITL_LON,
    compose,
    evidence_for_event,
    event_delivery_for_event,
    post_detection,
    wait_for_evidence,
)


pytestmark = [pytest.mark.integration, pytest.mark.black_box]


def test_signed_telemetry_reaches_core(flying_drone):
    """Signed telemetry reaches the Core after the drone handshake."""
    telemetry = requests.get(f"{CORE}/telemetry/latest", timeout=5).json()
    assert telemetry["drone_id"] == "550e8400-e29b-41d4-a716-446655440000"
    assert telemetry["link_status"] != "STALE"


def test_detection_creates_hashed_evidence(flying_drone):
    """The Core fetches and hashes evidence while cloud sync is stopped."""
    compose(GS_DIR, "stop", "cloud-sync")
    time.sleep(6)
    response = post_detection()
    assert response.status_code == 200
    event = response.json()
    assert event["new_event"] is True
    assert event["telemetry_distance_s"] < 2

    evidence = wait_for_evidence(event["event_id"])
    assert evidence["creation_status"] == "ready"
    assert evidence["cloud_status"] == "pending"
    assert evidence["cloud_attempts"] == 0
    assert evidence["cloud_last_error"] is None
    assert event_delivery_for_event(event["event_id"]) == {
        "cloud_status": "pending",
        "cloud_attempts": 0,
        "cloud_last_error": None,
    }

    folder = next(EVIDENCE_DIR.glob(f"*/{event['evidence_id']}"))
    video_path = folder / "video.mp4"
    assert video_path.is_file()
    metadata = json.loads((folder / "metadata.json").read_text())
    digest = hashlib.sha256(video_path.read_bytes()).hexdigest()
    assert digest == metadata["sha256"] == evidence["sha256"]
    assert abs(event["coordinates"]["latitude"] - SITL_LAT) < 0.01
    assert abs(event["coordinates"]["longitude"] - SITL_LON) < 0.01
    assert 0 < event["confidence_percent"] <= 100


def test_detections_in_one_episode_share_an_event(flying_drone):
    """Detections within five seconds reuse the episode's event."""
    time.sleep(6)
    first = post_detection().json()
    second = post_detection(offset_s=0).json()
    assert second == {"event_id": first["event_id"], "new_event": False}

