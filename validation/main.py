import os
import json
import sqlite3
import subprocess
import time
from pathlib import Path

import re, statistics
from datetime import datetime, timezone


REQUIRED_FIELDS = (
    "scenario_id",
    "category",
    "video_file",
    "outcome",
    "events_count",
    "time_to_alert_sec",
)

VALIDATION_DIR = Path(__file__).resolve().parent
REPO_DIR = VALIDATION_DIR.parent
MANIFEST_PATH = VALIDATION_DIR / "validation_manifest.json"
VIDEO_DIR = REPO_DIR / "edge" / "drone" / "videos"
DRONE_COMPOSE = REPO_DIR / "edge" / "drone" / "compose.yml"
GROUND_STATION_COMPOSE = REPO_DIR / "edge" / "ground-station" / "compose.yml"
VIDEO_START_PADDING_SEC = 5
EVENTS_DATABASE = (
    REPO_DIR
    / "edge"
    / "ground-station"
    / "data"
    / "database"
    / "ground-station.db"
)

FRAME_MS = re.compile(r'"?frame_processing_ms"?\s*[:=]\s*([\d.]+)')
DECODE_MS = re.compile(r'"?decode_ms"?\s*[:=]\s*([\d.]+)')
PREDICTION_MS = re.compile(r'"?predict_ms"?\s*[:=]\s*([\d.]+)')

def frame_times_ms(since):
    """(total_ms, decode_ms, predict_ms) for every 'frame processed' line logged since `since`."""
    result = subprocess.run(
        [
            "docker", "compose", "-f", str(GROUND_STATION_COMPOSE),
            "logs", "--no-color", "--since", since.isoformat(), "inference-service",
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    timings = []
    for line in result.stdout.splitlines():
        if "frame processed" not in line:
            continue
        m_total = FRAME_MS.search(line)
        m_decode = DECODE_MS.search(line)
        m_predict = PREDICTION_MS.search(line)
        if m_total and m_decode and m_predict:
            timings.append((
                float(m_total.group(1)),
                float(m_decode.group(1)),
                float(m_predict.group(1)),
            ))
    return timings


def print_frame_timing(times, warmup=5):
    times = times[warmup:]
    if not times:
        print("  frame timing: no 'frame processed' lines found")
        return

    totals, decodes, predicts = zip(*times)
    avg_total = statistics.mean(totals)
    avg_decode = statistics.mean(decodes)
    avg_predict = statistics.mean(predicts)
    print(
        f"Avg processing time:  "
        f"total={avg_total:.0f} ms, "
        f"decode={avg_decode:.0f} ms, "
        f"predict={avg_predict:.0f} ms"
    )

    return {
        "total": avg_total,
        "decode": avg_decode,
        "predict": avg_predict
    }

def wait_for_events_database(timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if EVENTS_DATABASE.is_file():
            try:
                with sqlite3.connect(EVENTS_DATABASE, timeout=1) as database:
                    database.execute("SELECT event_id FROM events LIMIT 0")
                return
            except sqlite3.OperationalError as error:
                if "no such table: events" not in str(error):
                    raise
        time.sleep(0.25)
    raise TimeoutError(f"Ground station events database was not ready: {EVENTS_DATABASE}")


def read_events():
    with sqlite3.connect(EVENTS_DATABASE, timeout=5) as database:
        database.row_factory = sqlite3.Row
        rows = database.execute(
            "SELECT event_id, created_at, cloud_payload_json FROM events "
            "ORDER BY created_at, event_id"
        ).fetchall()
    return {row["event_id"]: dict(row) for row in rows}


def padded_video_path(video_path):
    padded_path = video_path.with_name(
        f"{video_path.stem}_padded_{VIDEO_START_PADDING_SEC}s.mp4"
    )
    if (
        not padded_path.is_file()
        or video_path.stat().st_mtime_ns > padded_path.stat().st_mtime_ns
    ):
        subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(video_path),
                "-vf", f"tpad=start_duration={VIDEO_START_PADDING_SEC}:color=black",
                "-c:v", "libx264", "-preset", "veryfast", "-g", "30", "-an",
                str(padded_path),
            ],
            check=True,
        )
    return padded_path


def print_scenario_events(record, previous_event_ids):
    current_events = read_events()
    new_events = [
        event
        for event_id, event in current_events.items()
        if event_id not in previous_event_ids
    ]

    actual_count = len(new_events)
    expected_count = record["events_count"]
    print(
        f"{record['scenario_id']}: {actual_count} event(s); "
        f"expected {expected_count}"
    )
    if not new_events:
        print("  No alerts recorded.")
        return

    for event in new_events:
        print(
            json.dumps(
                {
                    "event_id": event["event_id"],
                    "created_at": event["created_at"],
                    "alert": json.loads(event["cloud_payload_json"]),
                },
                indent=2,
            )
        )


def main():
    if not MANIFEST_PATH.exists():
        print("validation_manifest.json file does not exist. Please create the file and try again.")
        return

    try:
        with MANIFEST_PATH.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError) as error:
        print(f"Could not read {MANIFEST_PATH}: {error}")
        return

    records = data.get("results") if isinstance(data, dict) else data
    if not isinstance(records, list):
        print('Expected a JSON list of records or an object with a "results" list.')
        return

    for index, record in enumerate(records, start=1):
        if not isinstance(record, dict):
            print(f"Record {index} must be a JSON object.")
            return
        missing = [field for field in REQUIRED_FIELDS if field not in record]
        if missing:
            print(f"Record {index} is missing fields: {', '.join(missing)}")
            return

    scenario_timings = []

    for index, record in enumerate(records):
        video_file = str(record["video_file"])
        source_video_path = VIDEO_DIR / video_file

        try:
            if not source_video_path.is_file():
                raise FileNotFoundError(f"Video file does not exist: {source_video_path}")

            video_path = padded_video_path(source_video_path)
            os.environ["VIDEO_FILE"] = video_path.name

            duration_result = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1", str(video_path),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            video_duration = float(duration_result.stdout.strip())
            if video_duration <= 0:
                raise ValueError("Video duration must be greater than zero.")

            since = datetime.now(timezone.utc)

            run_ground_station_command = [
                "docker", "compose", "-f", str(GROUND_STATION_COMPOSE),
                "up", "-d"
            ]

            run_drone_command = [
                "docker", "compose", "-f", str(DRONE_COMPOSE),
                "up", "-d", "camera", "sitl",
            ]
            
            subprocess.run(run_ground_station_command, check=True)
            wait_for_events_database()
            previous_event_ids = set(read_events())
            time.sleep(5)

            subprocess.run(run_drone_command, check=True)
            logs = subprocess.Popen(
                [
                    "docker", "compose", "-f", str(DRONE_COMPOSE),
                    "logs", "--follow", "--no-color", "camera",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            try:
                for line in logs.stdout:
                    if "camera: video stream has started" in line:
                        video_started_at = time.monotonic()
                        break
                else:
                    raise RuntimeError("Camera logs ended before the video stream started.")
            finally:
                logs.terminate()
                logs.wait()
            remaining = video_duration - (time.monotonic() - video_started_at)
            if remaining > 0:
                time.sleep(remaining)



            subprocess.run(
                ["docker", "compose", "-f", str(DRONE_COMPOSE), "stop"],
                check=True,
            )
            
            time.sleep(10)
            processing_times = frame_times_ms(since)
        except (
            OSError,
            sqlite3.Error,
            subprocess.CalledProcessError,
            RuntimeError,
            ValueError,
        ) as error:
            print(f"Scenario failed: {error}")
            return

        try:
            print_scenario_events(record, previous_event_ids)
            avg_timings = print_frame_timing(processing_times)
            scenario_timings.append(avg_timings)
        except (OSError, sqlite3.Error, json.JSONDecodeError) as error:
            print(f"Could not read scenario events: {error}")
            return

        if index < len(records) - 1:
            time.sleep(5.5)

    if scenario_timings:
        avg_total = statistics.mean(r["total"] for r in scenario_timings)
        avg_decode = statistics.mean(r["decode"] for r in scenario_timings)
        avg_predict = statistics.mean(r["predict"] for r in scenario_timings)

        print(
            f"Overall avg processing time ({len(scenario_timings)} runs): "
            f"total={avg_total:.0f} ms, "
            f"decode={avg_decode:.0f} ms, "
            f"predict={avg_predict:.0f} ms"
        )


        subprocess.run(
            ["docker", "compose", "-f", str(GROUND_STATION_COMPOSE), "stop"],
            check=True,
        )

if __name__ == "__main__":
    main()

    