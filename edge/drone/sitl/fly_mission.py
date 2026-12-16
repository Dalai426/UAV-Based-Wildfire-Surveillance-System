import json
import os
import sys
import time

import requests
from pymavlink import mavutil
import sentinel_client as sc

# The simulator's channel 0 (TCP 5762, see start_sitl.sh): ArduPilot accepts unsigned messages here,
# so this script can hand over the signing key without signing its own messages
# The simulator waits for this connection before it starts
# MAVProxy uses channel 1 (TCP 5760), where signatures are checked, and forwards the telemetry to the ground station
CONNECTION = "tcp:127.0.0.1:5762"

# ArduCopter setting controlling drone autonomous behavior
# bitmask -> 1 (allow arming) + 2 (allow takeoff) = 3
AUTO_OPTIONS = 3

# What a failed handshake can raise:
#   requests.RequestException  ground station or gateway unreachable, timeout, HTTP error
#   OSError                    certificate files missing or unreadable
#   ValueError                 certificate or signature check failed, malformed answer
#   KeyError                   field missing in the ground station's answer
#   RuntimeError               ground station did not activate the session
# Any other error is a bug in the code and should stop the script
HANDSHAKE_ERRORS = (requests.RequestException, OSError, ValueError, KeyError, RuntimeError)

# Where the camera finds its MediaMTX publish credential: a folder in memory shared with
# the camera container, which can only read it (see compose.yml)
MEDIA_CREDENTIAL_PATH = "/media-credential/credential.json"

# MAVLink signing timestamps count 10 microsecond steps since 1 January 2015 (Unix time 1420070400)
SIGNING_EPOCH = 1420070400

def log(message):
    print(f"mission: {message}", flush=True)


def connect():
    """Connect to the flight controller, waiting until the simulator is up."""
    while True:
        try:
            link = mavutil.mavlink_connection(CONNECTION, source_system=250)
            if link.wait_heartbeat(timeout=10):
                return link
        except OSError:
            pass   # simulator not started yet
        time.sleep(2)


def start_session():
    """
    SENTINEL handshake with the ground station, through the gateway.

    Retries every 2 seconds until it works: the mission must not start without a session.
    """
    while True:
        try:
            return sc.establish_session()
        except HANDSHAKE_ERRORS as error:
            log(f"SENTINEL handshake failed ({type(error).__name__}: {error}), retrying in 2s")
        time.sleep(2)


def enable_signing(link, session_key):
    """
    Give ArduPilot the session key. From then on it signs everything it sends and
    drops unsigned messages on every channel except channel 0, this script's.

    ArduPilot does not answer SETUP_SIGNING, so success is read from its heartbeats:
    once they arrive signed, signing is on. If they don't, the mission must not start.
    """
    # The signing timestamp must match the current time. ArduPilot adds 60 seconds to the
    # timestamp it is given (replay protection after a reboot), so send it 60 seconds early
    # Otherwise ArduPilot runs a minute ahead and drops the Core's signed messages as too old
    timestamp = int((time.time() - 60 - SIGNING_EPOCH) * 100_000)
    link.mav.setup_signing_send(link.target_system, link.target_component,
                                list(session_key), timestamp)

    # Heartbeats arrive once per second. Older, unsigned ones may still be waiting
    # in the connection, so allow a few seconds for the first signed one
    deadline = time.time() + 5
    while time.time() < deadline:
        heartbeat = link.recv_match(type="HEARTBEAT", blocking=True, timeout=deadline - time.time())
        if heartbeat is None:
            break
        # Only the flight controller (component 1) reports its own signing
        if heartbeat.get_srcComponent() != 1:
            continue
        if heartbeat._header.incompat_flags & mavutil.mavlink.MAVLINK_IFLAG_SIGNED:
            return
    raise RuntimeError("ArduPilot did not switch on signing, the mission is not started")


def disable_signing(link):
    """
    Switch signing off on ArduPilot: an all-zero key with timestamp 0 means "no signing".

    Sent while disarmed (ArduPilot refuses key changes when armed) and before the revoke,
    so the flight controller never keeps signing with a key the ground station has ended.
    """
    link.mav.setup_signing_send(link.target_system, link.target_component, [0] * 32, 0)


def set_parameter(link, name, value):
    """Change one flight controller setting and wait until the flight controller answers."""
    # Send the setting's name and new value. INT32: the setting holds a whole number
    link.mav.param_set_send(link.target_system, link.target_component, name.encode(),
                            value, mavutil.mavlink.MAV_PARAM_TYPE_INT32)

    # The flight controller answers with a PARAM_VALUE message. Answers about other
    # settings can arrive too, so keep reading until the one for this setting shows up
    while True:
        reply = link.recv_match(type="PARAM_VALUE", blocking=True, timeout=5)
        # None: no answer within 5 seconds. Carry on anyway; the value is not checked here
        if reply is None or reply.param_id == name:
            return


def request_status_messages(link):
    """
    Ask the flight controller to send, once per second:
    SYS_STATUS (pre-arm checks passed?) and EKF_STATUS_REPORT (position estimate ready?).
    """
    for message_id in (mavutil.mavlink.MAVLINK_MSG_ID_SYS_STATUS,
                       mavutil.mavlink.MAVLINK_MSG_ID_EKF_STATUS_REPORT):
        link.mav.command_long_send(link.target_system, link.target_component,
                                   mavutil.mavlink.MAV_CMD_SET_MESSAGE_INTERVAL, 0,
                                   message_id, 1_000_000, 0, 0, 0, 0, 0)


def load_plan(path):
    """
    Read a QGroundControl .plan file and return the mission as a list of items.

    Each item is (frame, command, auto_continue, params), with the seven MAVLink
    params: p1-p4, latitude, longitude, altitude. Item 0 is the home position, as
    ArduPilot expects.
    """
    mission = json.loads(open(path).read())["mission"]

    home_lat, home_lon, home_alt = mission["plannedHomePosition"]
    items = [(mavutil.mavlink.MAV_FRAME_GLOBAL, mavutil.mavlink.MAV_CMD_NAV_WAYPOINT, True,
              [0, 0, 0, 0, home_lat, home_lon, home_alt])]

    for item in mission["items"]:
        params = [0 if value is None else value for value in item["params"]]
        items.append((item["frame"], item["command"], item.get("autoContinue", True), params))
    return items


def send_item(link, seq, item):
    """Send one mission item. Latitude and longitude go as whole numbers (degrees x 10^7)."""
    frame, command, auto_continue, (p1, p2, p3, p4, lat, lon, alt) = item
    link.mav.mission_item_int_send(link.target_system, link.target_component, seq, frame, command,
                                   0, int(auto_continue), p1, p2, p3, p4,
                                   int(round(lat * 1e7)), int(round(lon * 1e7)), alt)


def upload_mission(link, path):
    """
    Send the mission to the flight controller, item by item, as it asks for them.

    Announcing the number of items starts a new upload that replaces the old mission.
    """
    items = load_plan(path)
    count = len(items)
    link.waypoint_count_send(count)
    while True:
        message = link.recv_match(type=["MISSION_REQUEST", "MISSION_REQUEST_INT", "MISSION_ACK"],
                                  blocking=True, timeout=10)
        if message is None:
            raise RuntimeError("the flight controller stopped asking for mission items")
        if message.get_type() == "MISSION_ACK":
            if message.type != mavutil.mavlink.MAV_MISSION_ACCEPTED:
                raise RuntimeError(f"mission rejected (code {message.type})")
            return count
        send_item(link, message.seq, items[message.seq])


def stored_mission_count(link):
    """Ask the flight controller how many mission items it has stored."""
    link.waypoint_request_list_send()
    reply = link.recv_match(type="MISSION_COUNT", blocking=True, timeout=5)
    return reply.count if reply else None


def upload_with_retries(link, path, attempts=5):
    """
    Upload the mission and check that the drone really stored it. Right after the
    simulator starts it can drop out of the upload, so a failed attempt is repeated.
    """
    for attempt in range(1, attempts + 1):
        try:
            count = upload_mission(link, path)
            if stored_mission_count(link) == count:
                return count
            log(f"upload attempt {attempt}: the drone did not store all items")
        except RuntimeError as error:
            log(f"upload attempt {attempt} failed: {error}")
        time.sleep(5)
    raise RuntimeError(f"mission upload failed after {attempts} attempts")


def wait_until_ready(link):
    """
    Wait until the drone can arm in AUTO: pre-arm checks pass and the position estimate is ready.
    """
    # 1. The general pre-arm checks pass (sensors settled, GPS fix)
    while True:
        status = link.recv_match(type="SYS_STATUS", blocking=True, timeout=5)
        if status and status.onboard_control_sensors_health & mavutil.mavlink.MAV_SYS_STATUS_PREARM_CHECK:
            break

    # 2. The position estimate is ready. AUTO needs it, but the pre-arm checks above don't
    #    include it: it is checked only when arming ("Arm: Need Position Estimate")
    #    On the ground, ArduPilot accepts either flag: position known, or known once airborne
    position_ready = mavutil.mavlink.EKF_POS_HORIZ_ABS | mavutil.mavlink.EKF_PRED_POS_HORIZ_ABS
    while True:
        report = link.recv_match(type="EKF_STATUS_REPORT", blocking=True, timeout=5)
        if report and report.flags & position_ready:
            return


def arm_in_auto(link):
    """
    Switch to AUTO and arm. If the drone is not armed within 2 seconds, try again 2 seconds later.

    Success is read from the flight controller's HEARTBEAT,
    not from COMMAND_ACK: the confirmation of set_mode can arrive before the one for arming.
    """
    while True:
        link.set_mode("AUTO")
        link.arducopter_arm()

        # Heartbeats arrive once per second; give the drone 2 seconds to report "armed"
        deadline = time.time() + 2
        while time.time() < deadline:
            heartbeat = link.recv_match(type="HEARTBEAT", blocking=True, timeout=deadline - time.time())
            if heartbeat is None:
                break
            # Only the flight controller (component 1) reports the drone's state
            if heartbeat.get_srcComponent() != 1:
                continue
            if heartbeat.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED:
                return
        time.sleep(2)


def wait_until_landed(link):
    """
    Wait until the drone has landed and disarmed itself.

    The flight plan ends with LAND, and ArduCopter disarms on its own after touchdown.
    """
    while True:
        heartbeat = link.recv_match(type="HEARTBEAT", blocking=True, timeout=5)
        # No heartbeat for 5 seconds: keep waiting, a missing heartbeat does not mean landed
        if heartbeat is None:
            continue
        # Only the flight controller (component 1) reports the drone's state
        if heartbeat.get_srcComponent() != 1:
            continue
        if not heartbeat.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED:
            return


def write_media_credential(session_key):
    """
    Give the camera the credential for publishing video to MediaMTX

    Only the derived credential, never the session key, which also signs MAVLink
    Written to a temporary file first and then renamed, so the camera never reads half a file
    """
    content = json.dumps({
        "drone_id": sc.DRONE_ID,
        "credential": sc.derive_media_credential(session_key),
    })
    temporary = MEDIA_CREDENTIAL_PATH + ".tmp"
    # 0600: only the owner can read it
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as file:
        file.write(content)
    os.replace(temporary, MEDIA_CREDENTIAL_PATH)


def remove_media_credential():
    """Take the credential away from the camera, e.g. after the flight. No file is fine"""
    try:
        os.remove(MEDIA_CREDENTIAL_PATH)
    except FileNotFoundError:
        pass


def end_session(session_key):
    """
    Revoke the SENTINEL session after the mission.

    Retries every 2 seconds until it works, so the session does not stay active.
    The revoke only talks to the network, so only network and HTTP errors are expected.
    """
    while True:
        try:
            sc.revokeSession(session_key)
            log("SENTINEL session revoked")
            return
        except requests.RequestException as error:
            # 401: the ground station has no active session with this key, e.g. an earlier
            # revoke went through but its answer was lost. Retrying cannot change that
            if error.response is not None and error.response.status_code == 401:
                log("SENTINEL session already ended on the ground station")
                return
            log(f"SENTINEL revoke failed ({type(error).__name__}: {error}), retrying in 2s")
        time.sleep(2)


def main():
    path = sys.argv[1]   # the flight plan, e.g. /missions/flight.plan

    # 1. Connect to the simulated flight controller (waits until the simulator is up)
    link = connect()
    log("connected to flight controller")

    # A credential left behind by an earlier run belongs to a session that is over
    remove_media_credential()

    # 2. Initialize SENTINEL handshake
    session_key = start_session()
    log("SENTINEL session established")

    # Steps 3 to 6 run before take-off. If one of them fails, the drone stays on the ground,
    # so the session is ended instead of staying active without a flight
    try:
        # Give the camera its MediaMTX credential before arming: it starts streaming when the drone arms
        write_media_credential(session_key)
        log("MediaMTX credential ready for the camera")
        # 3. Hand the session key to ArduPilot. It refuses a new key while armed, so this comes before arming
        enable_signing(link, session_key)
        log("MAVLink signing on, the flight controller signs its messages")
        # 4. Prepare the drone: ask for the status messages this script needs, and allow
        #    arming and taking off in AUTO mode without a pilot
        request_status_messages(link)
        set_parameter(link, "AUTO_OPTIONS", AUTO_OPTIONS)
        # 5. Upload the flight plan and make sure the drone stored all of it
        count = upload_with_retries(link, path)
        log(f"mission uploaded and stored ({count} items), waiting until the drone is ready to fly")
        # 6. Wait for the pre-arm checks and the position estimate, then start the mission
        wait_until_ready(link)
        arm_in_auto(link)
    except RuntimeError:
        log("mission not started, switching signing off and ending the SENTINEL session")
        remove_media_credential()
        disable_signing(link)
        end_session(session_key)
        raise
    log("armed in AUTO, mission started")

    # 7. Wait until the mission's LAND has finished and the drone disarmed itself
    wait_until_landed(link)
    log("landed and disarmed, mission finished")

    # 8. Take the camera's credential away, switch signing off on the flight controller,
    #    then end the SENTINEL session
    remove_media_credential()
    disable_signing(link)
    log("MAVLink signing off")
    end_session(session_key)


if __name__ == "__main__":
    main()
