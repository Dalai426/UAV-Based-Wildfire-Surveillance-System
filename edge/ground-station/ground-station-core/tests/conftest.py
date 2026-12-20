import pytest
from fastapi.testclient import TestClient

from app import main
from shared_test_helpers import TEL


@pytest.fixture
def client(monkeypatch):
    saved = []

    monkeypatch.setattr(main, "episode_event_id", None)
    monkeypatch.setattr(main, "episode_last_detection", None)
    monkeypatch.setattr(main, "insert_event", lambda **kwargs: saved.append(kwargs))
    monkeypatch.setattr(main, "insert_evidence", lambda request: None)

    async def no_fetch(request, detection_time):
        pass

    monkeypatch.setattr(main, "fetch_evidence_later", no_fetch)
    monkeypatch.setattr(
        main.telemetry_state,
        "position_at",
        lambda timestamp: (TEL, 0.1),
    )
    test_client = TestClient(main.app)
    test_client.saved = saved
    return test_client
