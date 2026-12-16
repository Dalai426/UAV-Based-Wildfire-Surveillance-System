import asyncio
import os
import uuid
from datetime import datetime, timezone
import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)

from pydantic import ValidationError
import base64
import binascii
from cryptography import x509
from datetime import timedelta, timezone
import ipaddress

from app.db import (
    insert_event,
    insert_evidence,
    get_event,
    get_evidence,
    list_event_evidence,
    init_db,
    mark_evidence_failed,
    mark_evidence_ready,
)

from app.evidence import EvidenceUnavailableError, create_evidence

from app.models.evidence import CreateEvidence, Evidence
from app.models.events import CreateEventRequest, DetectionEvent
from app.models.auth import (
    HandshakeCompleteRequest,
    HandshakeInitResponse,
    HandshakeInitRequest,
    RevokeRequest,
)
from app.auth.handshake import (
    create_handshake,
    complete_handshake,
)
from app.auth.authorize import authorize_session, authorize_media_publish
from app.auth.db import (
    initialise_sentinel_database,
    revoke_flight_session,
    get_active_flight,
    expire_old_sessions,
    session_key_is_active,
)
from app.telemetry import STALE_AFTER_S, TelemetryState, run_telemetry_forever
from shared_logger.logger import setup_logger
import logging

# logger setup
log = setup_logger(name="ground-station-core", level=logging.INFO)

# Main Ground Station Core HTTP API
app = FastAPI(
    title="Ground Station Core",
)


# Temporary MVP configuration
#
# Later these will be determined dynamically from authenticated
# drone sessions instead of environment variables
DRONE_ID = os.environ["DRONE_ID"]
STREAM_KEY = os.environ["STREAM_KEY"]

# Maximum requested interval for event evidence, in seconds
MAX_EVENT_EVIDENCE_SECONDS = 20

# Seconds of footage before and after the detection time X:
# the clip is [X - CLIP_PADDING_S, X + CLIP_PADDING_S]
CLIP_PADDING_S = 5

# Extra wait before fetching the clip: MediaMTX writes its recording
# in 1-second parts, so the newest footage reaches the disk a bit later
MEDIAMTX_WRITE_DELAY_S = 2

# How often the Core checks whether the drone's session has expired
SESSION_CHECK_INTERVAL_S = 60

# A detection at most this many seconds after the previous one belongs
# to the same fire (episode) and joins its event instead of creating one
EPISODE_GAP_S = 5

# Temporary detection values for manual testing
# TEST_EVENT_VALUES = {
#     "ground_station_id": "test-ground-station",
#     "ground_station": {},
#     "confidence_percent": 95.0,
#     "status": "detected",
#     "coordinates": {
#         "longitude": 9.92,
#         "latitude": 57.05,
#     },
#     "drone": {
#         "speed": 0.0,
#         "altitude": 50.0,
#         "battery_status": "100%",
#     },
# }

# Event values that neither the detection nor the telemetry provides yet
# (the ground station ID will later come from authentication)
PLACEHOLDER_EVENT_VALUES = {
    "ground_station_id": "test-ground-station",
    "ground_station": {},
    "status": "detected",
}


# Latest telemetry from the drone
#
# Filled by the telemetry receiver (app/telemetry.py),
# read by GET /telemetry/latest
telemetry_state = TelemetryState()

# The background task that runs the telemetry receiver
#
# We keep a reference to it: asyncio only keeps weak references
# to tasks, so an unreferenced task could disappear mid-run
telemetry_task = None

# The task that ends expired sessions, kept so it is not garbage-collected
session_check_task = None

# The current fire episode: its event and when fire was last seen
#
# Kept in memory only: after a restart, the next detection
# simply starts a new event
episode_event_id = None
episode_last_detection = None


def safe_validation_errors(exc: RequestValidationError | ValidationError):
    return [
        {
            "loc": error.get("loc"),
            "msg": error.get("msg"),
            "type": error.get("type"),
        }
        for error in exc.errors()
    ]


@app.on_event("startup")
def startup():
    """
    Initialize local persistent storage when Core starts.
    """

    init_db()
    initialise_sentinel_database()
    log.info("ground station core started", extra={"ctx": {"drone_id": DRONE_ID}})


@app.on_event("startup")
async def start_telemetry_receiver():
    """
    Start receiving the drone's telemetry in the background.

    It runs as an asyncio task next to the API, so the API stays
    responsive while telemetry keeps arriving.
    """

    global telemetry_task, session_check_task

    # After a Core restart the drone may still be mid-flight with an active session:
    # restore its key, so receive_telemetry signs from the first message
    # An expired session is not restored: get_active_flight skips it
    session = get_active_flight(DRONE_ID)
    if session is not None:
        telemetry_state.signing_key = session["session_key"]
        log.info("MAVLink signing restored", extra={"ctx": {"drone_id": DRONE_ID}})

    telemetry_task = asyncio.create_task(run_telemetry_forever(telemetry_state))
    telemetry_task.add_done_callback(_on_telemetry_done)

    session_check_task = asyncio.create_task(expire_sessions_forever())


async def end_expired_sessions():
    """
    End sessions that were never revoked once they are older than SESSION_MAX_AGE_S
    """
    for drone_id in expire_old_sessions():
        log.warning("session expired", extra={"ctx": {"drone_id": drone_id}})

    # Stop using the key once its session has ended: without a key the Core
    # ignores all telemetry until the next handshake (see TelemetryState.update)
    key = telemetry_state.signing_key
    if key is not None and not session_key_is_active(key):
        telemetry_state.signing_key = None
        if telemetry_state.mavsdk is not None:
            await telemetry_state.mavsdk.disable_signing()
        log.info("MAVLink signing off, session ended")


async def expire_sessions_forever():
    while True:
        await asyncio.sleep(SESSION_CHECK_INTERVAL_S)
        try:
            await end_expired_sessions()
        except Exception:
            # A failed check must not stop later checks
            log.exception("session expiry check failed")


# callback that catches crashes or unexpected exits
def _on_telemetry_done(task: asyncio.Task):
    if task.cancelled():
        return

    exc = task.exception()
    if exc is not None:
        log.error(
            "telemetry receiver task crashed",
            exc_info=(type(exc), exc, exc.__traceback__),
        )


@app.on_event("shutdown")
async def stop_telemetry_receiver():
    """
    Stop the telemetry receiver when the Core shuts down.
    """

    log.info("ground station core shutting down")
    if telemetry_task is not None:
        telemetry_task.cancel()
    if session_check_task is not None:
        session_check_task.cancel()


@app.exception_handler(RequestValidationError)
async def log_request_validation(request: Request, exc: RequestValidationError):
    log.warning(
        "request validation failed",
        extra={
            "ctx": {
                "path": request.url.path,
                "method": request.method,
                "client": request.client.host if request.client else None,
                "errors": safe_validation_errors(exc),
            }
        },
    )
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(HTTPException)
async def log_http_exception(request: Request, exc: HTTPException):
    level = logging.ERROR if exc.status_code >= 500 else logging.WARNING
    log.log(
        level,
        "http error",
        extra={
            "ctx": {
                "path": request.url.path,
                "method": request.method,
                "client": request.client.host if request.client else None,
                "status": exc.status_code,
                "detail": exc.detail,
            }
        },
    )
    return await http_exception_handler(request, exc)


@app.exception_handler(ValidationError)
async def log_internal_validation(request: Request, exc: ValidationError):
    log.error(
        "internal validation failed",
        extra={
            "ctx": {
                "path": request.url.path,
                "method": request.method,
                "errors": safe_validation_errors(exc),
            }
        },
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal data validation failed"},
    )


@app.exception_handler(Exception)
async def log_unhandled_exception(request: Request, exc: Exception):
    log.error(
        "unhandled exception",
        exc_info=(type(exc), exc, exc.__traceback__),
        extra={
            "ctx": {
                "path": request.url.path,
                "method": request.method,
                "client": request.client.host if request.client else None,
            }
        },
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )


async def save_evidence(request: CreateEvidence) -> Evidence:
    """Create evidence and report failures with IDs for retry."""
    ctx = {"event_id": request.event_id, "evidence_id": request.evidence_id}
    try:
        # Read the original detection time from the saved event.
        event = get_event(request.event_id)

        if event is None:
            raise ValueError(f"Event {request.event_id} not found")

        detection_time = DetectionEvent.model_validate_json(
            event["cloud_payload_json"]
        ).detection_time

        # Download the footage and save the video and metadata.
        # Returns a completed Evidence model.
        evidence = await create_evidence(request, detection_time)

        # Store the file details and mark this evidence ready
        mark_evidence_ready(evidence)
        log.info("evidence ready", extra={"ctx": ctx})
        return evidence

    except (httpx.HTTPError, EvidenceUnavailableError) as exc:
        # MediaMTX could not supply footage for this detection.
        log.exception("MediaMTX evidence retrieval failed", extra={"ctx": ctx})
        mark_evidence_failed(request.evidence_id)

        raise HTTPException(
            status_code=502,
            detail={
                "message": "MediaMTX evidence retrieval failed",
                "event_id": request.event_id,
                "evidence_id": request.evidence_id,
            },
        ) from exc

    except (OSError, ValidationError) as exc:
        # Saving files or validating evidence metadata failed
        log.exception("evidence storage or validation failed", extra={"ctx": ctx})
        mark_evidence_failed(request.evidence_id)

        raise HTTPException(
            status_code=500,
            detail={
                "message": "Evidence storage or validation failed",
                "event_id": request.event_id,
                "evidence_id": request.evidence_id,
            },
        ) from exc


async def fetch_evidence_later(request: CreateEvidence):
    """
    Wait until the footage after the detection is recorded,
    then fetch it from MediaMTX and store it as evidence.
    """

    await asyncio.sleep(CLIP_PADDING_S + MEDIAMTX_WRITE_DELAY_S)

    # A failure is already marked in the database and can be retried
    try:
        await save_evidence(request)
    except HTTPException:
        # save_evidence logs expected failures with the original exception.
        return
    except Exception:
        log.exception(
            "unexpected error creating evidence",
            extra={
                "ctx": {
                    "event_id": request.event_id,
                    "evidence_id": request.evidence_id,
                }
            },
        )
        mark_evidence_failed(request.evidence_id)


@app.post("/events")
async def create_event(
    request: CreateEventRequest,
    background_tasks: BackgroundTasks,
):
    """
    Create a wildfire event from a detection reported by inference.

    The event gets the drone's telemetry at the detection time X.
    The clip around X is fetched in the background, once the footage
    after X has been recorded, so the answer comes back right away.
    """

    # Require a timezone-aware timestamp
    #
    # Example:
    # 2026-10-30T10:00:00+00:00
    if request.detection_time.tzinfo is None:
        raise HTTPException(
            status_code=400,
            detail="detection_time must include timezone",
        )

    detection_time = request.detection_time.astimezone(timezone.utc)

    global episode_event_id, episode_last_detection

    # Same fire as the previous detection: extend its episode,
    # without a new event or clip
    if (
        episode_last_detection is not None
        and detection_time - episode_last_detection <= timedelta(seconds=EPISODE_GAP_S)
    ):
        episode_last_detection = max(episode_last_detection, detection_time)
        log.debug(
            "detection joined existing episode",
            extra={"ctx": {"event_id": episode_event_id}},
        )
        return {"event_id": episode_event_id, "new_event": False}

    # Where the drone was when the frame was seen
    telemetry, distance_s = telemetry_state.position_at(detection_time.timestamp())

    # No position close enough to X (or only 0,0 before the GPS is ready):
    # create no event
    if telemetry is None or (telemetry["lat"] == 0 and telemetry["lon"] == 0):
        nearest = "none" if distance_s is None else f"{distance_s:.1f} s"
        raise HTTPException(
            status_code=409,
            detail=f"no drone position within {STALE_AFTER_S} s "
            f"of detection_time (nearest: {nearest})",
        )

    # Ground speed from the north and east velocity (Pythagoras);
    # velocity can be missing in the first moment after connecting
    north = telemetry["vel_north_m_s"] or 0.0
    east = telemetry["vel_east_m_s"] or 0.0

    # The battery is reported a few seconds after connecting
    battery = telemetry["battery_pct"]

    # Generate the permanent event identity once
    event_id = str(uuid.uuid4())
    evidence_id = str(uuid.uuid4())

    # Persist the event before attempting evidence creation
    # If MediaMTX or evidence creation fails, the event is
    # still known and can be retried with the same event_id
    cloud_event = DetectionEvent.model_validate(
        {
            **PLACEHOLDER_EVENT_VALUES,
            "event_id": event_id,
            "drone_id": DRONE_ID,
            "detection_time": detection_time,
            "confidence_percent": request.confidence_percent,
            "footage_duration": 2 * CLIP_PADDING_S,
            "coordinates": {
                "latitude": telemetry["lat"],
                "longitude": telemetry["lon"],
            },
            "drone": {
                "speed": (north**2 + east**2) ** 0.5,
                # Slightly below 0 on the ground; the event needs >= 0
                "altitude": max(0.0, telemetry["alt_rel_home_m"]),
                "battery_status": "unknown" if battery is None else f"{battery:.0f}%",
            },
        }
    )

    insert_event(
        event_id=event_id,
        drone_id=DRONE_ID,
        cloud_payload_json=cloud_event.model_dump_json(),
    )
    log.info(
        "event created",
        extra={
            "ctx": {
                "event_id": event_id,
                "evidence_id": evidence_id,
                "confidence_percent": request.confidence_percent,
                "detection_time": detection_time.isoformat(),
                "telemetry_distance_s": (
                    None if distance_s is None else round(float(distance_s), 3)
                ),
            }
        },
    )

    # This event starts a new fire episode
    episode_event_id = event_id
    episode_last_detection = detection_time

    # Save the pending evidence record
    evidence_request = CreateEvidence(
        evidence_id=evidence_id,
        event_id=event_id,
        drone_id=DRONE_ID,
        stream_key=STREAM_KEY,
        requested_start=detection_time - timedelta(seconds=CLIP_PADDING_S),
        requested_end=detection_time + timedelta(seconds=CLIP_PADDING_S),
    )

    # Create a separate pending record for the evidence attempt
    insert_evidence(evidence_request)

    # Fetch the clip after this answer has been sent
    background_tasks.add_task(fetch_evidence_later, evidence_request)

    return {
        "event_id": event_id,
        "new_event": True,
        "evidence_id": evidence_id,
        "evidence_status": "pending",
        "telemetry_distance_s": (
            None if distance_s is None else round(float(distance_s), 3)
        ),
    }


@app.post("/evidence/{evidence_id}/retry")
async def retry_evidence(evidence_id: str):
    log.info("evidence retry requested", extra={"ctx": {"evidence_id": evidence_id}})

    # Load the original inputs so retries reuse the same identity,
    # source stream, and requested interval
    record = get_evidence(evidence_id)

    if record is None:
        raise HTTPException(
            status_code=404,
            detail="evidence not found",
        )

    # Convert stored inputs into the request model
    # Pydantic parses the saved timestamp strings as datetimes
    evidence_request = CreateEvidence(
        evidence_id=record["evidence_id"],
        event_id=record["event_id"],
        drone_id=record["drone_id"],
        stream_key=record["stream_key"],
        requested_start=record["requested_start"],
        requested_end=record["requested_end"],
    )

    # Reuse the creation workflow and update evidence state
    evidence = await save_evidence(evidence_request)

    return {
        "event_id": evidence.event_id,
        "status": "ready",
        "evidence": evidence,
    }


@app.get("/events/{event_id}")
def read_event(
    event_id: str,
):
    """
    Inspect the local state of an event.
    """

    event = get_event(event_id)

    if event is None:
        raise HTTPException(
            status_code=404,
            detail="event not found",
        )

    # Include each clip's creation state and file details
    return {
        **event,
        "evidence": list_event_evidence(event_id),
    }


@app.get("/telemetry/latest")
def read_latest_telemetry():
    """
    The drone's latest telemetry: position, altitude, speed,
    attitude, battery, flight mode and the link status.
    """

    return {
        "drone_id": DRONE_ID,
        **telemetry_state.snapshot(),
    }


@app.post(
    "/sentinel/handshake/init",
    response_model=HandshakeInitResponse,
)
async def initialise_handshake(request: HandshakeInitRequest):

    nonce_drone = decode_base64(
        request.nonce_drone,
        "nonce_drone",
    )

    if len(nonce_drone) != 32:
        raise HTTPException(
            status_code=400,
            detail="Drone nonce must be 32 bytes",
        )

    try:
        drone_cert_pem = request.drone_certificate.encode("ascii")

        # Validate that the supplied data is a PEM certificate.
        x509.load_pem_x509_certificate(drone_cert_pem)

        response = create_handshake(
            drone_id=request.drone_id,
            nonce_drone=nonce_drone,
            drone_cert_pem=drone_cert_pem,
        )

        log.info(
            "handshake init accepted",
            extra={"ctx": {"drone_id": request.drone_id}},
        )
        return response

    except ValueError as exc:
        log.warning(
            "handshake init rejected",
            extra={
                "ctx": {
                    "drone_id": request.drone_id,
                    "error_type": type(exc).__name__,
                }
            },
        )
        raise HTTPException(
            status_code=401,
            detail="Drone authentication failed",
        ) from exc


@app.post("/sentinel/handshake/complete")
async def finish_handshake(request: HandshakeCompleteRequest):
    # Only the confirmation check answers 401: an error while switching signing on
    # below is a Core problem, not a failed confirmation
    try:
        result = complete_handshake(
            handshake_id=request.handshake_id,
            drone_confirmation=request.confirmation,
        )

    except ValueError as exc:
        log.warning(
            "handshake confirmation failed",
            extra={"ctx": {"error_type": type(exc).__name__}},
        )

        raise HTTPException(
            status_code=401,
            detail="Session key confirmation failed",
        ) from exc

    # complete_handshake saved the session key in the database: use it for MAVLink signing
    # Stored on telemetry_state so a later telemetry reconnect signs again
    session_key = get_active_flight(result["drone_id"])["session_key"]
    telemetry_state.signing_key = session_key

    # Telemetry already connected: switch signing on now
    # Otherwise receive_telemetry does it when it connects
    if telemetry_state.mavsdk is not None:
        await telemetry_state.mavsdk.enable_signing(session_key)
        log.info("MAVLink signing on", extra={"ctx": {"drone_id": result["drone_id"]}})

    log.info(
        "session established",
        extra={"ctx": {"drone_id": result["drone_id"]}},
    )

    return {
        "status": "authenticated",
        "message": "SENTINEL session established",
    }


@app.post("/revoke/session")
async def missionComplete(request: RevokeRequest):
    try:
        authorize_session(
            request.drone_id,
            session=base64.b64decode(
                request.session,
                validate=True,
            ),
        )
        # The drone has already switched signing off on ArduPilot: stop signing and checking too
        telemetry_state.signing_key = None
        if telemetry_state.mavsdk is not None:
            await telemetry_state.mavsdk.disable_signing()
            log.info("MAVLink signing off", extra={"ctx": {"drone_id": request.drone_id}})

        revoke_flight_session(request.drone_id)

        log.info("session revoked", extra={"ctx": {"drone_id": request.drone_id}})

        return {
            "status": "revoked",
            "message": "SENTINEL session revoked",
        }
    except ValueError as exc:
        log.warning(
            "session revoke rejected",
            extra={
                "ctx": {
                    "drone_id": request.drone_id,
                    "error_type": type(exc).__name__,
                }
            },
        )
        raise HTTPException(
            status_code=401,
            detail="Session key confirmation failed",
        ) from exc


# Demo only: MEDIAMTX_EXTRA_TRUSTED_IPS=172.20.0.1 in .env lets this computer watch the video (VLC)
# Docker shows every connection from outside the GS network as its gateway, 172.20.0.1,
# so this also lets the drone and devices on the same network watch; publishing still needs the credential
MEDIAMTX_EXTRA_TRUSTED_IPS = os.environ.get("MEDIAMTX_EXTRA_TRUSTED_IPS", "")
TRUSTED_NETS = [
    ipaddress.ip_network(n.strip())
    for n in f"172.20.0.10,172.20.0.11,172.20.0.12,172.20.0.13,{MEDIAMTX_EXTRA_TRUSTED_IPS}".split(",")
    if n.strip()
]


def is_trusted_ip(client_ip: str) -> bool:
    try:
        address = ipaddress.ip_address(client_ip)
        return any(address in network for network in TRUSTED_NETS)
    except ValueError:
        return False


# What MediaMTX may let each client do
# Trusted GS containers only read the live video (inference) and fetch recordings (Core)
# The drone only publishes, and only to the configured stream path
TRUSTED_ACTIONS = {"read", "playback"}


@app.post("/auth/mediamtx")
async def mediamtx_auth(request: Request):
    client_ip = None
    drone_id = None
    action = None
    path = None
    try:
        data = await request.json()
        client_ip = data.get("ip", "")
        action = data.get("action")
        path = data.get("path")
        if client_ip and is_trusted_ip(client_ip):
            if action not in TRUSTED_ACTIONS:
                raise ValueError("Action not allowed for trusted services")
            log.info(
                "MediaMTX trusted service authenticated",
                extra={"ctx": {"client_ip": client_ip, "action": action}},
            )
            return {"message": f"Trusted service {client_ip}"}
        if action != "publish" or path != STREAM_KEY:
            raise ValueError("Drones may only publish to the stream path")
        drone_id = data.get("user")
        credential = data.get("password")
        if not drone_id or not credential:
            raise ValueError("Missing drone credentials")
        # Credential derived from the session key, never the key itself (see authorize.py)
        authorize_media_publish(drone_id, credential)
        log.info(
            "MediaMTX drone authenticated",
            extra={"ctx": {"client_ip": client_ip, "drone_id": drone_id, "action": action}},
        )
        return {"message": "Authentication successful"}
    except ValueError as exc:
        # The credential is never logged
        log.warning(
            "MediaMTX authentication rejected",
            extra={
                "ctx": {
                    "client_ip": client_ip,
                    "drone_id": drone_id,
                    "action": action,
                    "path": path,
                    "error_type": type(exc).__name__,
                }
            },
        )
        raise HTTPException(
            status_code=401, detail="Invalid drone credentials"
        ) from exc
    except Exception as exc:
        log.exception(
            "MediaMTX authentication service error",
            extra={"ctx": {"client_ip": client_ip, "drone_id": drone_id}},
        )
        raise HTTPException(
            status_code=500, detail="Authentication service error"
        ) from exc


def decode_base64(value: str, field_name: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid Base64 value: {field_name}",
        ) from exc
