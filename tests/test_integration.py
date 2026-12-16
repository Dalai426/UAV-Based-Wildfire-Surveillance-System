import json, os, sqlite3, subprocess, time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest, requests


ROOT = Path(__file__).resolve().parents[1]               
GS_DIR, DRONE_DIR = ROOT / "edge/ground-station", ROOT / "edge/drone"
DB = GS_DIR / "data/database/ground-station.db"
PLAYBACK, STREAM_KEY = "http://localhost:9996", "d7f3a91c"
SITL_LAT, SITL_LON = 55.767, 12.383                      

# (clip, duration s, expected events, second at which fire becomes visible)
SCENARIOS = [
    ("heinola_104", 30, 1, 0),
    ("flame", 30, 1, 12),
]

###

import hashlib   

CORE, GATEWAY = "http://127.0.0.1:8080", "http://localhost:8081"
EVIDENCE_DIR = GS_DIR / "data/evidence"
NEUTRAL_CLIP = "karkkila_44.mp4"  


###

def compose(cwd, *args, env=None):
    command = ["docker", "compose"]
    if cwd == GS_DIR:
        command.extend(["-f", "compose.yml", "-f", "compose.test.yml"])
    subprocess.run([*command, *args], cwd=cwd, check=True,
                   env={**os.environ, **(env or {})})


def all_events():
    with sqlite3.connect(DB) as c:
        return {eid: json.loads(p) for eid, p in
                c.execute("SELECT event_id, cloud_payload_json FROM events")}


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


def stream_segments(after):
    response = requests.get(
        f"{PLAYBACK}/list",
        params={"path": STREAM_KEY},
        timeout=5,
    )
    response.raise_for_status()
    segments = response.json()
    if not isinstance(segments, list):
        raise RuntimeError(
            f"MediaMTX returned no segment list for {STREAM_KEY}: {segments}"
        )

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


def inference_logs_since(started_at):
    result = subprocess.run(
        [
            "docker", "compose",
            "-f", "compose.yml", "-f", "compose.test.yml",
            "logs", "--no-color",
            "--since", started_at.isoformat(), "inference-service",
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
    t0 = datetime.now(timezone.utc)
    compose(DRONE_DIR, "up", "-d", env={"VIDEO_FILE": f"{clip}.mp4"})
    try:
        wait_for_camera_stream()
        time.sleep(duration_s + 3)
    finally:
        compose(DRONE_DIR, "down")
    time.sleep(10)                                       
    events = all_events()
    segments = stream_segments(t0)
    recorded_duration = sum(float(segment["duration"]) for _, segment in segments)
    return (
        segments[0][0],
        recorded_duration,
        {e: events[e] for e in set(events) - before},
        inference_logs_since(t0),
    )

def wait_for_link_status(expected_status, timeout_s=30):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            t = requests.get(f"{CORE}/telemetry/latest", timeout=5).json()
            if t["link_status"] == expected_status:
                return
        except requests.RequestException:
            pass
        time.sleep(1)
    raise TimeoutError(f"Link status did not become {expected_status}")

#####
def post_detection(offset_s=-1.0, confidence=90):
    t = datetime.now(timezone.utc) + timedelta(seconds=offset_s)
    return requests.post(f"{CORE}/events", timeout=10, json={
        "detection_time": t.isoformat(), "confidence_percent": confidence})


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



@pytest.fixture(scope="module")
def local_stack():
    compose(GS_DIR, "up", "-d", "media-server", "ground-station-core", "gateway")
    wait_for_core()


@pytest.fixture(scope="module")
def flying_drone(local_stack):
    compose(GS_DIR, "stop", "inference-service", "cloud-sync")
    compose(DRONE_DIR, "up", "-d", env={"VIDEO_FILE": NEUTRAL_CLIP})
    try:
        wait_for_camera_stream()
        time.sleep(10)                     
        yield
    finally:
        compose(DRONE_DIR, "down")


def test_local_events_are_sent_to_cloud(flying_drone):
    """With CloudSync running, a detection creates an event and its evidence
    is uploaded to the cloud."""

    r = post_detection().json()
    assert r["new_event"] is True and r["telemetry_distance_s"] < 2
    evidence = wait_for_evidence(r["event_id"])

    compose(GS_DIR, "up", "cloud-sync")
    time.sleep(6)                                   

    assert evidence["creation_status"] == "ready"
    assert evidence["cloud_status"] == "sent"
    assert evidence["cloud_last_error"] is None

#####


@pytest.mark.integration
@pytest.mark.parametrize("method,path", [
    ("post", "/events"), ("get", "/telemetry/latest"),
    ("get", "/events/x"), ("post", "/auth/mediamtx")])
def test_gateway_hides_internal_endpoints(local_stack, method, path):
    """The gateway answers 404 for the Core's internal endpoints."""

    r = requests.request(method, f"{GATEWAY}{path}", json={}, timeout=5)
    assert r.status_code == 404


@pytest.mark.integration
@pytest.mark.parametrize("body", [
    {"ip": "8.8.8.8"},                                         
    {"ip": "8.8.8.8", "user": "x", "password": "!"},
    {"ip": "8.8.8.8", "user": "x", "password": "AAAA"}])       
def test_mediamtx_auth_rejects_bad_credentials(local_stack, body):
    """The Core refuses stream access with missing, malformed or wrong credentials."""

    assert requests.post(f"{CORE}/auth/mediamtx", json=body, timeout=5).status_code == 401


@pytest.mark.integration
def test_core_rejects_invalid_detections(local_stack):
    """The Core rejects a timestamp without timezone (400), a confidence
    above 100 (422) and a detection with no telemetry nearby (409)."""  

    naive = requests.post(f"{CORE}/events", timeout=5, json={
        "detection_time": "2026-12-11T08:00:00", "confidence_percent": 90})
    assert naive.status_code == 400
    assert post_detection(confidence=150).status_code == 422
    assert post_detection(offset_s=-3600).status_code == 409   



@pytest.mark.integration
def test_signed_telemetry_reaches_core(flying_drone):
    """After the handshake, the drone's signed telemetry reaches the Core
    and the link is not stale."""

    t = requests.get(f"{CORE}/telemetry/latest", timeout=5).json()
    assert t["drone_id"] == "550e8400-e29b-41d4-a716-446655440000"
    assert t["link_status"] != "STALE"


@pytest.mark.integration
def test_detection_creates_hashed_evidence(flying_drone):
    """A detection creates an event using nearby telemetry, and the Core
    fetches the clip from MediaMTX and stores it locally while CloudSync is stopped."""

    compose(GS_DIR, "stop", "cloud-sync")
    time.sleep(6)                                   
    r = post_detection().json()
    assert r["new_event"] is True and r["telemetry_distance_s"] < 2
    evidence = wait_for_evidence(r["event_id"])
    assert evidence["creation_status"] == "ready"
    assert evidence["cloud_status"] == "pending"
    assert evidence["cloud_attempts"] == 0
    assert evidence["cloud_last_error"] is None

    assert event_delivery_for_event(r["event_id"]) == {
        "cloud_status": "pending",
        "cloud_attempts": 0,
        "cloud_last_error": None,
    }

    folder = next(EVIDENCE_DIR.glob(f"*/{r['evidence_id']}"))
    video_path = folder / "video.mp4"
    assert video_path.is_file()
    meta = json.loads((folder / "metadata.json").read_text())
    digest = hashlib.sha256(video_path.read_bytes()).hexdigest()
    assert digest == meta["sha256"] == evidence["sha256"]


@pytest.mark.integration
def test_detections_in_one_episode_share_an_event(flying_drone):
    """A second detection within 5 s joins the existing event instead of
        creating a new one."""

    time.sleep(6)
    first = post_detection().json()
    second = post_detection(offset_s=0).json()
    assert second == {"event_id": first["event_id"], "new_event": False}


@pytest.mark.integration
def test_event_survives_mediamtx_outage(flying_drone):
    """With MediaMTX stopped, the Core still saves the event and marks
    its evidence as failed."""

    time.sleep(6)
    compose(GS_DIR, "stop", "media-server")
    try:
        r = post_detection()
        assert r.status_code == 200                
        assert wait_for_evidence(r.json()["event_id"])["creation_status"] == "failed"
    finally:
        compose(GS_DIR, "start", "media-server")

@pytest.mark.integration
def test_reconnection_to_gsCore_after_drone_disconnection(flying_drone):
    """After the drone disconnects and reconnects, the Core still receives
    signed telemetry from the drone."""

    sitl_id = subprocess.run(["docker", "compose", "ps", "-q", "sitl"], capture_output=True, text=True, check=True).stdout.strip()
    assert sitl_id, "Could not find SITL container ID"
    networks = json.loads(subprocess.run(["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", sitl_id], capture_output=True, text=True).stdout)
    drone_net = next(iter(networks))
    wait_for_link_status("OK")

    subprocess.run(["docker", "network", "disconnect", drone_net, sitl_id], check=True)

    wait_for_link_status("STALE", timeout_s=30)

    subprocess.run(["docker", "network", "connect", drone_net, sitl_id], check=True)

    wait_for_link_status("OK", timeout_s=30)
    t = requests.get(f"{CORE}/telemetry/latest", timeout=5).json()
    assert t["drone_id"] == "550e8400-e29b-41d4-a716-446655440000"
    assert t["link_status"] == "OK"

#####


@pytest.mark.integration
@pytest.mark.parametrize("clip,duration,expected,fire_at", SCENARIOS)
def test_scenario(clip, duration, expected, fire_at):
    """End to end: a clip streamed from the simulated drone produces the
    expected events, with plausible time, position, confidence and evidence."""


    start, recorded_duration, new, inference_logs = run_scenario(clip, duration)
    assert recorded_duration >= duration - 5, (
        f"{clip}: MediaMTX recorded only {recorded_duration:.1f} seconds"
    )
    if expected:
        assert "fire detected" in inference_logs, (
            f"{clip}: inference did not log a fire detection"
        )
        assert "event details" in inference_logs, (
            f"{clip}: inference did not log a successful Core response"
        )
    else:
        assert "fire detected" not in inference_logs, (
            f"{clip}: inference reported a fire in a negative scenario"
        )

    assert len(new) == expected, f"{clip}: got {len(new)} events"
    for event_id, p in new.items():
        det = datetime.fromisoformat(p["detection_time"].replace("Z", "+00:00"))
        assert start <= det <= start + timedelta(seconds=duration + 5)
        if fire_at is not None:
            assert det >= start + timedelta(seconds=fire_at - 1), "alert before fire visible"
        assert abs(p["coordinates"]["latitude"] - SITL_LAT) < 0.01
        assert abs(p["coordinates"]["longitude"] - SITL_LON) < 0.01
        assert 0 < p["confidence_percent"] <= 100
        evidence = evidence_for_event(event_id)
        assert evidence, f"No evidence record found for {event_id}"
        assert len(evidence) == 1, f"Expected 1 evidence record for {event_id}, got {len(evidence)}"
        assert evidence[0]["creation_status"] == "ready"
        if expected >= 1:
            assert p["confidence_percent"] > 50, f"Expected confidence > 50 for {event_id}, got {p['confidence_percent']}"
        

