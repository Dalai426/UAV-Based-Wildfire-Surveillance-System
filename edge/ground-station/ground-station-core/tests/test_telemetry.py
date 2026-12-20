import pytest

from app import telemetry
from app.telemetry import TelemetryState


pytestmark = [pytest.mark.unit, pytest.mark.white_box]

SESSION_KEY = b"k" * 32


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
    state.signing_key = SESSION_KEY  # updates only count during a session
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
    state.signing_key = SESSION_KEY  # updates only count during a session
    state.update(lat=55.767, lon=12.383)

    sample, distance = state.position_at(detection_time)

    assert (sample is not None) is has_sample
    assert distance == pytest.approx(detection_time - 100.0)


def test_update_ignored_without_session():
    # Between flights there is no key: unsigned telemetry must change nothing
    state = TelemetryState()
    state.update(lat=55.767, lon=12.383, armed=True)

    assert state.snapshot()["lat"] is None
    assert state.link_status() == telemetry.LinkStatus.NO_LINK
