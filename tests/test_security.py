import pytest
import requests

from tests.shared import CORE, GATEWAY


pytestmark = [
    pytest.mark.security,
    pytest.mark.integration,
    pytest.mark.black_box,
]


@pytest.mark.parametrize(
    "method,path",
    [
        ("post", "/events"),
        ("get", "/telemetry/latest"),
        ("get", "/events/x"),
        ("post", "/auth/mediamtx"),
    ],
)
def test_gateway_hides_internal_endpoints(local_stack, method, path):
    response = requests.request(method, f"{GATEWAY}{path}", json={}, timeout=5)
    assert response.status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"ip": "8.8.8.8"},
        {"ip": "8.8.8.8", "user": "x", "password": "!"},
        {"ip": "8.8.8.8", "user": "x", "password": "AAAA"},
    ],
)
def test_mediamtx_auth_rejects_bad_credentials(local_stack, body):
    response = requests.post(f"{CORE}/auth/mediamtx", json=body, timeout=5)
    assert response.status_code == 401


def test_core_rejects_invalid_detections(local_stack):
    """Malformed timestamps and confidence are rejected, as is missing telemetry."""
    naive = requests.post(
        f"{CORE}/events",
        timeout=5,
        json={
            "detection_time": "2026-12-11T08:00:00",
            "confidence_percent": 90,
        },
    )
    invalid_confidence = requests.post(
        f"{CORE}/events",
        timeout=5,
        json={
            "detection_time": "2026-12-11T08:00:00+00:00",
            "confidence_percent": 150,
        },
    )
    no_telemetry = requests.post(
        f"{CORE}/events",
        timeout=5,
        json={
            "detection_time": "2026-12-11T07:00:00+00:00",
            "confidence_percent": 90,
        },
    )
    assert naive.status_code == 400
    assert invalid_confidence.status_code == 422
    assert no_telemetry.status_code == 409
