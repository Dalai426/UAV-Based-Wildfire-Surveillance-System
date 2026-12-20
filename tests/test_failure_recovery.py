import json
import subprocess
import time
from datetime import datetime, timedelta, timezone
import re

import pytest
import requests
from contextlib import ExitStack

from tests.shared import (
    CORE,
    DRONE_DIR,
    GS_DIR,
    EVIDENCE_DIR,
    STREAM_KEY,
    compose,
    post_detection,
    wait_for_cloud_uploads,
    wait_for_evidence,
    wait_for_link_status,
    all_events,
    event_delivery_for_event,
    evidence_for_event,
    recorded_spans,
    service_logs_since,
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

    event_id = event["event_id"]
    evidence = wait_for_evidence(event_id)
    assert evidence["creation_status"] == "ready"
    assert evidence["cloud_status"] == "pending"
    assert event_delivery_for_event(event_id)["cloud_status"] == "pending"

    compose(GS_DIR, "up", "-d", "cloud-sync")
    uploaded_event, uploaded_evidence = wait_for_cloud_uploads(event_id)
    assert uploaded_event["cloud_status"] == "sent"
    assert uploaded_evidence["cloud_status"] == "sent"
    assert uploaded_evidence["cloud_last_error"] is None


@pytest.mark.integration
def test_event_survives_mediamtx_outage(flying_drone):
    """Core saves the event and keeps its clip pending while retrying playback."""
    time.sleep(6)  # Let the previous detection episode end.
    compose(GS_DIR, "stop", "media-server")
    try:
        started_at = datetime.now(timezone.utc)
        response = post_detection()
        assert response.status_code == 200

        event = response.json()
        assert event["new_event"] is True
        assert event["event_id"] in all_events()

        # Two failures for this clip confirm that Core tried a second fetch.
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            logs = service_logs_since(started_at, "ground-station-core")
            failures = [
                line for line in logs.splitlines()
                if "MediaMTX evidence retrieval failed" in line
                and event["evidence_id"] in line
            ]
            if len(failures) >= 2:
                break
            time.sleep(1)
        else:
            pytest.fail(f"Core did not retry evidence {event['evidence_id']} within 90s")

        rows = evidence_for_event(event["event_id"])
        assert len(rows) == 1
        assert rows[0]["creation_status"] == "pending"
    finally:
        compose(GS_DIR, "start", "media-server")


@pytest.mark.integration
def test_evidence_recovers_after_mediamtx_restart(flying_drone):
    """Core recovers the original clip when MediaMTX playback returns."""
    time.sleep(6)  # Let the previous detection episode end.
    detection_time = datetime.now(timezone.utc)

    def covers_detection(span):
        start = datetime.fromisoformat(span["start"].replace("Z", "+00:00"))
        end = start + timedelta(seconds=span["duration"])
        return start <= detection_time < end

    print("Waiting for MediaMTX to record the detection moment...", flush=True)

    # Confirm the footage exists before taking playback offline.
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if any(covers_detection(span) for span in recorded_spans()):
            break
        time.sleep(1)
    else:
        pytest.fail("MediaMTX did not record the detection moment")

    compose(GS_DIR, "stop", "media-server")
    try:
        started_at = datetime.now(timezone.utc)
        response = requests.post(
            f"{CORE}/events",
            json={
                "detection_time": detection_time.isoformat(),
                "confidence_percent": 90,
            },
            timeout=10,
        )
        response.raise_for_status()
        event = response.json()
        assert event["new_event"] is True

        print("MediaMTX is offline. Waiting for Core's first fetch to fail...", flush=True)

        # Keep playback offline until this clip's first fetch has failed.
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            logs = service_logs_since(started_at, "ground-station-core")
            if any(
                "MediaMTX evidence retrieval failed" in line
                and event["evidence_id"] in line
                for line in logs.splitlines()
            ):
                break
            time.sleep(1)
        else:
            pytest.fail("Core did not attempt to fetch the clip during the outage")

        rows = evidence_for_event(event["event_id"])
        assert len(rows) == 1
        assert rows[0]["creation_status"] == "pending"
    finally:
        compose(GS_DIR, "start", "media-server")

    print("MediaMTX restarted. Waiting for Core to recover the clip...", flush=True)

    # Core's automatic retry should save the same clip.
    evidence = wait_for_evidence(event["event_id"], timeout_s=90)
    assert evidence["creation_status"] == "ready"

    clips = list(EVIDENCE_DIR.glob(f"*/{event['evidence_id']}/video.mp4"))
    assert len(clips) == 1
    assert clips[0].stat().st_size > 0


def test_reconnection_to_core_after_drone_disconnection(flying_drone):
    """Telemetry and video resume after the drone network is restored."""

    def docker(*args):
        return subprocess.check_output(
            ["docker", *args], cwd=DRONE_DIR, text=True
        ).strip()

    def wait_for(check, message):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(1)
        pytest.fail(message)

    # Identify the drone's active video session before the outage.
    wait_for_link_status("OK")
    camera = docker("compose", "ps", "-q", "camera")
    sitl = docker("compose", "ps", "-q", "sitl")
    started = docker("inspect", "-f", "{{.State.StartedAt}}", camera)
    logs = service_logs_since(datetime.fromisoformat(started.replace("Z", "+00:00")), "media-server")
    sessions = re.findall(
        rf"\[RTSPS\] \[session ([^\]]+)\] is publishing to path '{re.escape(STREAM_KEY)}'",
        logs,
    )
    assert sessions, "Drone was not publishing video before the outage"
    closed = f"[RTSPS] [session {sessions[-1]}] destroyed"
    assert closed not in logs, "Video session had already closed"

    # Disconnect both containers and restore them even if a check fails.
    outage = datetime.now(timezone.utc)
    with ExitStack() as restore:
        for service, container in (("camera", camera), ("sitl", sitl)):
            networks = json.loads(docker("inspect", "-f", "{{json .NetworkSettings.Networks}}", container))
            network, endpoint = next(iter(networks.items()))
            docker("network", "disconnect", network, container)
            restore.callback(docker, "network", "connect", "--alias", service,
                             "--ip", endpoint["IPAddress"], network, container)

        wait_for_link_status("STALE")
        wait_for(lambda: closed in service_logs_since(outage, "media-server"),
                 "Drone video session did not close during the outage")
        reconnected = datetime.now(timezone.utc)

    # Both channels must produce fresh data after reconnection.
    wait_for_link_status("OK")
    telemetry = requests.get(f"{CORE}/telemetry/latest", timeout=5).json()
    assert datetime.fromisoformat(telemetry["last_position_utc"]) >= reconnected

    def new_recording():
        return any(
            datetime.fromisoformat(span["start"].replace("Z", "+00:00")) >= reconnected
            and span["duration"] > 0
            for span in recorded_spans()
        )

    wait_for(new_recording, "No new video was recorded after reconnection")

