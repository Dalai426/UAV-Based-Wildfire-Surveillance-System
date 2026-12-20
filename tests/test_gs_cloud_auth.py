import os
import httpx
import pytest
from pathlib import Path
import importlib.util
import sys
import ssl
from datetime import datetime, timezone
import json
import uuid

pytestmark = [pytest.mark.integration]

# 1. Add the cloud-sync directory to Python's import path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
CLOUD_SYNC = PROJECT_ROOT / "edge/ground-station/cloud-sync"
sys.path.insert(0, str(CLOUD_SYNC))
AUTH_PATH = CLOUD_SYNC / "app/auth.py"
API_PATH = CLOUD_SYNC / "app/api.py"

# auth
spec_auth = importlib.util.spec_from_file_location("auth", AUTH_PATH)
if spec_auth is None or spec_auth.loader is None:
    raise ImportError(f"Could not load module from {AUTH_PATH}")
auth = importlib.util.module_from_spec(spec_auth)
spec_auth.loader.exec_module(auth)

# api
spec_api = importlib.util.spec_from_file_location("api", API_PATH)
if spec_api is None or spec_api.loader is None:
    raise ImportError(f"Could not load module from {API_PATH}")
api = importlib.util.module_from_spec(spec_api)
spec_api.loader.exec_module(api)

# AWS IoT Credentials Provider configuration
ENDPOINT = "c1ve6zt4i027sy.credentials.iot.eu-north-1.amazonaws.com"
ROLE_ALIAS = os.environ.get("IOT_ROLE_ALIAS", "GSRoleAlias")

# Intentionally invalid certificate
CERT_FILE = "tests/test_assets/cloud_invalid_certs/invalid-client.crt"
KEY_FILE = "tests/test_assets/cloud_invalid_certs/invalid-client.key"

DEFAULT_CERTS_DIR = PROJECT_ROOT / "infrastructure/gs_certificates"
CLOUD_CERTS_DIR = Path(os.environ.get("CLOUD_CERTS_DIR") or DEFAULT_CERTS_DIR)

VALID_CERT = CLOUD_CERTS_DIR / "certificate.pem.crt"
VALID_KEY = CLOUD_CERTS_DIR / "private.pem.key"
ROOT_CA = CLOUD_CERTS_DIR / "AmazonRootCA1.pem"


def test_invalid_certificate_rejected():
    assert os.path.exists(CERT_FILE)
    assert os.path.exists(KEY_FILE)
    ssl_context = ssl.create_default_context()
    ssl_context.load_cert_chain(
        certfile=CERT_FILE,
        keyfile=KEY_FILE,
    )
    with httpx.Client(
        verify=ssl_context,
        timeout=10.0,
    ) as client:
        with pytest.raises(
            (httpx.HTTPStatusError, httpx.RemoteProtocolError, httpx.ConnectError)
        ) as error:
            auth.fetch_iot_credentials(
                client=client,
                endpoint=ENDPOINT,
                role_alias=ROLE_ALIAS,
            )
        exc = error.value
        print(f"\n[Rejected as expected] {type(exc).__name__}: {exc}")


def test_valid_certificate_returns_credentials():
    ssl_context = ssl.create_default_context(cafile=str(ROOT_CA))
    ssl_context.load_cert_chain(
        certfile=str(VALID_CERT),
        keyfile=str(VALID_KEY),
    )

    with httpx.Client(
        verify=ssl_context,
        timeout=10.0,
    ) as client:

        credentials = auth.fetch_iot_credentials(
            client=client,
            endpoint=ENDPOINT,
            role_alias=ROLE_ALIAS,
        )
    assert credentials.access_key_id
    assert credentials.secret_access_key.get_secret_value()
    assert credentials.session_token.get_secret_value()
    assert credentials.expiration > datetime.now(timezone.utc)


def test_assume_wrong_role_by_valid_certs():
    ssl_context = ssl.create_default_context(cafile=str(ROOT_CA))
    ssl_context.load_cert_chain(
        certfile=str(VALID_CERT),
        keyfile=str(VALID_KEY),
    )
    with httpx.Client(
        verify=ssl_context,
        timeout=10.0,
    ) as client:
        with pytest.raises(
            (httpx.HTTPStatusError, httpx.RemoteProtocolError, httpx.ConnectError)
        ) as error:
            auth.fetch_iot_credentials(
                client=client,
                endpoint=ENDPOINT,
                role_alias="ADMIN",
            )

        exc = error.value
        print(f"\n[Rejected as expected] {type(exc).__name__}: {exc}")

        if isinstance(exc, httpx.HTTPStatusError):
            print(f"HTTP status: {exc.response.status_code}")
            print(f"Response body: {exc.response.text}")
            assert exc.response.status_code in (400, 401, 403)


def test_send_event_using_temporary_credentials():
    # 1. Retrieve temporary credentials using X.509
    ssl_context = ssl.create_default_context(cafile=str(ROOT_CA))
    ssl_context.load_cert_chain(
        certfile=str(VALID_CERT),
        keyfile=str(VALID_KEY),
    )

    with httpx.Client(
        verify=ssl_context,
        timeout=10.0,
    ) as client:

        credentials = auth.fetch_iot_credentials(
            client=client,
            endpoint=ENDPOINT,
            role_alias=ROLE_ALIAS,
        )

    payload = {
        "event_id": str(uuid.uuid4()),
        "ground_station_id": "GS-",
        "ground_station": {},
        "confidence_percent": 98.0,
        "detection_time": "2026-10-29T10:30:00Z",
        "footage_duration": 12.5,
        "status": "active",
        "coordinates": {"longitude": 12.5700, "latitude": 55.6780},
        "drone_id": "DRONE-001",
        "drone": {"speed": 15.5, "altitude": 120.0, "battery_status": "normal"},
    }

    payload_json = json.dumps(payload)
    with httpx.Client(timeout=15.0) as client:
        response = api.send_event(
            client=client,
            api_url="https://3bs1n2thya.execute-api.eu-north-1.amazonaws.com/prod/ground-station/alert",
            region="eu-north-1",
            credentials=credentials,
            payload_json=payload_json,
        )
        print(response)

    assert response.status_code in (200, 201, 202)
