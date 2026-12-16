import json
import subprocess
import time

import pytest
import requests

from tests.shared import (
    CORE,
    DRONE_DIR,
    GS_DIR,
    compose,
    post_detection,
    wait_for_cloud_upload,
    wait_for_evidence,
    wait_for_link_status,
)


pytestmark = [
    pytest.mark.failure_recovery,
    pytest.mark.integration,
    pytest.mark.black_box,
]


def test_local_events_are_sent_to_cloud(flying_drone):
    """A locally created event and its evidence upload after CloudSync starts."""
    response = post_detection()
    assert response.status_code == 200
    event = response.json()
    assert event["new_event"] is True
    assert event["telemetry_distance_s"] < 2

    evidence = wait_for_evidence(event["event_id"])
    compose(GS_DIR, "up", "-d", "cloud-sync")
    uploaded_evidence = wait_for_cloud_upload(event["event_id"])
    assert evidence["creation_status"] == "ready"
    assert uploaded_evidence["cloud_status"] == "sent"
    assert uploaded_evidence["cloud_last_error"] is None


def test_event_survives_mediamtx_outage(flying_drone):
    """The Core stores the event even when MediaMTX is unavailable."""
    time.sleep(6)
    compose(GS_DIR, "stop", "media-server")
    try:
        response = post_detection()
        assert response.status_code == 200
        evidence = wait_for_evidence(response.json()["event_id"])
        assert evidence["creation_status"] == "failed"
    finally:
        compose(GS_DIR, "start", "media-server")


def test_reconnection_to_core_after_drone_disconnection(flying_drone):
    """Signed telemetry resumes after the drone's network link is restored."""
    sitl_id = subprocess.run(
        ["docker", "compose", "ps", "-q", "sitl"],
        cwd=DRONE_DIR,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert sitl_id, "Could not find SITL container ID"
    networks = json.loads(
        subprocess.run(
            [
                "docker", "inspect", "-f",
                "{{json .NetworkSettings.Networks}}", sitl_id,
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    drone_network = next(iter(networks))
    wait_for_link_status("OK")
    subprocess.run(
        ["docker", "network", "disconnect", drone_network, sitl_id],
        check=True,
    )
    try:
        wait_for_link_status("STALE", timeout_s=30)
    finally:    docker compose exec camera python -c "import socket; print(socket.gethostbyname('sitl'))"
        subprocess.run(
            ["docker", "network", "connect", drone_network, sitl_id, "--alias", "sitl"],
            check=True,
        )
    wait_for_link_status("OK", timeout_s=30)
    telemetry = requests.get(f"{CORE}/telemetry/latest", timeout=5).json()
    assert telemetry["drone_id"] == "550e8400-e29b-41d4-a716-446655440000"
    assert telemetry["link_status"] == "OK"
