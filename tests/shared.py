import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests


ROOT = Path(__file__).resolve().parents[1]
GS_DIR = ROOT / "edge/ground-station"
DRONE_DIR = ROOT / "edge/drone"
DB = GS_DIR / "data/database/ground-station.db"
PLAYBACK = "http://media-server:9996"
STREAM_KEY = "d7f3a91c"
SITL_LAT, SITL_LON = 55.767, 12.383
CORE = "http://127.0.0.1:8080"
GATEWAY = "http://localhost:8081"
EVIDENCE_DIR = GS_DIR / "data/evidence"
NEUTRAL_CLIP = "karkkila_44.mp4"
SCENARIOS = [
    ("heinola_104", 30, 1, 0),
    ("heinola_53", 30, 1, 0),
    ("flame", 30, 1, 12),
]


def compose(cwd, *args, env=None):
    command = ["docker", "compose"]
    if cwd == GS_DIR:
        command.extend(["-f", "compose.yml", "-f", "compose.test.yml"])
    subprocess.run(
        [*command, *args],
        cwd=cwd,
        check=True,
        env={**os.environ, **(env or {})},
    )


def all_events():
    with sqlite3.connect(DB) as connection:
        return {
            event_id: json.loads(payload)
            for event_id, payload in connection.execute(
                "SELECT event_id, cloud_payload_json FROM events"
            )
        }


def evidence_for_event(event_id):
    with closing(sqlite3.connect(DB, timeout=5)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            SELECT creation_status, cloud_status, cloud_attempts,
                   cloud_last_error, sha256
            FROM evidence
            WHERE event_id = ?
            ORDER BY created_at, evidence_id
            """,
            (event_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def event_delivery_for_event(event_id):
    with closing(sqlite3.connect(DB, timeout=5)) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            """
            SELECT cloud_status, cloud_attempts, cloud_last_error
            FROM events
            WHERE event_id = ?
            """,
            (event_id,),
        ).fetchone()
    return dict(row) if row else None


def recorded_spans():
    # Asked from inside the Core: MediaMTX only lets trusted GS containers read
    fetch = (
        "import urllib.request; "
        f"print(urllib.request.urlopen('{PLAYBACK}/list?path={STREAM_KEY}', timeout=5).read().decode())"
    )
    result = subprocess.run(
        ["docker", "compose", "-f", "compose.yml", "-f", "compose.test.yml",
         "exec", "-T", "ground-station-core", "python", "-c", fetch],
        cwd=GS_DIR, check=True, capture_output=True, text=True,
    )
    segments = json.loads(result.stdout)
    if not isinstance(segments, list):
        raise RuntimeError(
            f"MediaMTX returned no segment list for {STREAM_KEY}: {segments}"
        )

    return segments


def stream_segments(after):
    segments = recorded_spans()
    matching_segments = []
    for segment in segments:
        start = datetime.fromisoformat(segment["start"].replace("Z", "+00:00"))
        if start >= after:
            matching_segments.append((start, segment))

    matching_segments.sort(key=lambda item: item[0])
    if not matching_segments:
        raise AssertionError(
            f"No recording segments for {STREAM_KEY} start at or after {after}"
        )
    return matching_segments


def service_logs_since(started_at, service):
    result = subprocess.run(
        [
            "docker", "compose",
            "-f", "compose.yml", "-f", "compose.test.yml",
            "logs", "--no-color",
            "--since", started_at.isoformat(), service,
        ],
        cwd=GS_DIR,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def wait_for_camera_stream(timeout_s=90):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        logs = subprocess.run(
            ["docker", "compose", "logs", "--no-color", "camera"],
            cwd=DRONE_DIR,
            check=True,
            capture_output=True,
            text=True,
        )
        if "camera: video stream has started" in logs.stdout:
            return
        time.sleep(1)
    raise TimeoutError("Drone camera did not start its video stream")


def run_scenario(clip, duration_s):
    before = set(all_events())
    compose(
        GS_DIR,
        "up", "-d",
        "media-server", "ground-station-core", "inference-service",
    )
    started_at = datetime.now(timezone.utc)
    compose(DRONE_DIR, "up", "-d", env={"VIDEO_FILE": f"{clip}.mp4"})
    try:
        wait_for_camera_stream()
        time.sleep(duration_s + 3)
    finally:
        compose(DRONE_DIR, "down")
    time.sleep(10)
    events = all_events()
    segments = stream_segments(started_at)
    recorded_duration = sum(float(segment["duration"]) for _, segment in segments)
    return (
        segments[0][0],
        recorded_duration,
        {event_id: events[event_id] for event_id in set(events) - before},
        service_logs_since(started_at, "inference-service"),
    )


def wait_for_link_status(expected_status, timeout_s=30):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            response = requests.get(f"{CORE}/telemetry/latest", timeout=5)
            if response.json()["link_status"] == expected_status:
                return
        except requests.RequestException:
            pass
        time.sleep(1)
    raise TimeoutError(f"Link status did not become {expected_status}")


def post_detection(offset_s=-1.0, confidence=90):
    detection_time = datetime.now(timezone.utc) + timedelta(seconds=offset_s)
    return requests.post(
        f"{CORE}/events",
        timeout=10,
        json={
            "detection_time": detection_time.isoformat(),
            "confidence_percent": confidence,
        },
    )


def wait_for_core(timeout_s=60):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if requests.get(f"{CORE}/telemetry/latest", timeout=2).ok:
                return
        except requests.RequestException:
            pass
        time.sleep(1)
    raise TimeoutError("Core did not start")


def wait_for_evidence(event_id, timeout_s=30):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        rows = evidence_for_event(event_id)
        if rows and rows[0]["creation_status"] in ("ready", "failed"):
            return rows[0]
        time.sleep(1)
    raise TimeoutError(f"evidence for {event_id} stayed pending")


def wait_for_cloud_uploads(event_id, timeout_s=60):
    deadline = time.monotonic() + timeout_s
    while True:
        event = event_delivery_for_event(event_id)
        rows = evidence_for_event(event_id)
        event_sent = event and event["cloud_status"] == "sent"
        evidence_sent = rows and rows[0]["cloud_status"] == "sent"
        if event_sent and evidence_sent:
            return event, rows[0]
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"Cloud delivery timed out for {event_id}: event={event}, evidence={rows}"
            )
        time.sleep(1)

