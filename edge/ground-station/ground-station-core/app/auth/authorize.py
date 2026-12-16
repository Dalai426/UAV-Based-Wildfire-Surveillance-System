from app.auth.db import get_last_active_session
import hashlib
import hmac

# Label for the drone's MediaMTX publish credential, the same bytes as on the drone
# Makes the credential differ from every other value derived from the session key
MEDIA_PUBLISH_LABEL = b"SENTINEL-MEDIAMTX-PUBLISH-v1" # 'b': raw bytes


def authorize_session(drone_id: str, session: bytes):

    resp = get_last_active_session(drone_id)

    if resp is None:
        raise ValueError(f"No active flight session found for drone '{drone_id}'")

    if not hmac.compare_digest(
        session,
        resp["session_key"],
    ):
        raise ValueError("Invalid session token")
    return {
        "drone_id": resp["drone_id"],
        "session": session,
        "status": resp["status"],
        "created_at": resp["created_at"],
    }


def authorize_media_publish(drone_id: str, credential: str):
    """
    Check the drone's credential for publishing video to MediaMTX

    The credential is HMAC-SHA256(session key, MEDIA_PUBLISH_LABEL) as hex, so the camera
    never holds the session key itself, which also signs MAVLink
    Raises ValueError if the drone has no active session or the credential does not match
    """
    resp = get_last_active_session(drone_id)

    if resp is None:
        raise ValueError(f"No active flight session found for drone '{drone_id}'")

    expected = hmac.new(
        resp["session_key"],
        MEDIA_PUBLISH_LABEL,
        hashlib.sha256,
    ).hexdigest()

    # Constant time, so response times reveal nothing about the expected value
    if not hmac.compare_digest(credential, expected):
        raise ValueError("Invalid media publish credential")
