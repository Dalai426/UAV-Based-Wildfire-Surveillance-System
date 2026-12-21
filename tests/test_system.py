import json
from datetime import datetime, timedelta

import pytest

from shared import SCENARIOS, SITL_LAT, SITL_LON, evidence_for_event, run_scenario


pytestmark = [
    pytest.mark.system,
    pytest.mark.integration,
    pytest.mark.acceptance,
    pytest.mark.black_box,
]


def confirmation_time_for_event(inference_logs, detection_time):
    for line in inference_logs.splitlines():
        if '"fire detected"' not in line:
            continue
        # Docker Compose can prepend the container name to the JSON log entry.
        entry = json.loads(line.split("|", 1)[-1].strip())
        frame_time = datetime.fromisoformat(entry["detection_time"].replace("Z", "+00:00"))
        if frame_time == detection_time:
            return entry["timestamp"]
    raise AssertionError(f"No fire confirmation logged for detection at {detection_time}")


@pytest.mark.parametrize("clip,duration,expected,fire_at", SCENARIOS)
def test_scenario_matches_acceptance_expectations(clip, duration, expected, fire_at):
    """Run a complete drone-to-ground-station scenario against expectations."""
    start, recorded_duration, new_events, inference_logs = run_scenario(
        clip, duration
    )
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

    assert len(new_events) == expected, f"{clip}: got {len(new_events)} events"
    for event_id, event in new_events.items():
        detection_time = datetime.fromisoformat(
            event["detection_time"].replace("Z", "+00:00")
        )
        confirmed_at = confirmation_time_for_event(inference_logs, detection_time)
        print(f"Alert timing: clip={clip}.mp4 event_id={event_id} confirmed_at={confirmed_at}")
        assert start <= detection_time <= start + timedelta(seconds=duration + 5)
        if fire_at is not None:
            assert detection_time >= start + timedelta(seconds=fire_at - 1), (
                "alert before fire visible"
            )
        assert abs(event["coordinates"]["latitude"] - SITL_LAT) < 0.01
        assert abs(event["coordinates"]["longitude"] - SITL_LON) < 0.01
        assert 0 < event["confidence_percent"] <= 100
        evidence = evidence_for_event(event_id)
        assert evidence, f"No evidence record found for {event_id}"
        assert len(evidence) == 1, (
            f"Expected 1 evidence record for {event_id}, got {len(evidence)}"
        )
        assert evidence[0]["creation_status"] == "ready"
        assert event["confidence_percent"] > 50
