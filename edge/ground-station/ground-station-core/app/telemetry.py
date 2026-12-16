import asyncio
import bisect
import logging
import os
import time
from collections import deque
from datetime import datetime, timezone
from enum import Enum
from mavsdk.asyncio import ComponentType, Configuration, Mavsdk
from mavsdk.asyncio.plugins.telemetry import TelemetryAsync, TelemetryError
from typing import Any

log = logging.getLogger("ground-station-core")


# Where the GSCore listens for the drone's MAVLink telemetry
# compose.yml publishes this port to the host
TELEMETRY_CONNECTION_URL = os.environ.get(
    "TELEMETRY_CONNECTION_URL",
    "udpin://0.0.0.0:14551",
)

# No position update for this long = the link counts as STALE
STALE_AFTER_S = 2.0

# How often we ask the autopilot to send telemetry (times per s)
TELEMETRY_RATE_HZ = 10.0

# How long to wait before reconnecting telemetry receiver failed
RETRY_AFTER_S = 5.0

# How long the telemetry history is kept, in seconds
# Matches MediaMTX's recordDeleteAfter (10m)
HISTORY_S = 600

# How many decimals the telemetry keeps when it is sent out
COORDINATE_DECIMALS = 7
OTHER_DECIMALS = 3


class LinkStatus(Enum):
    ERROR = "ERROR"
    NO_LINK = "NO LINK"
    STALE = "STALE"
    NO_FIX = "NO FIX"
    OK = "OK"


class TelemetryState:
    """
    The latest telemetry received from the drone, and what MAVLink signing needs.

    The telemetry receiver writes the telemetry and the current MAVSDK object, the API
    reads the telemetry. The SENTINEL endpoints write the signing key.

    Both run in the same asyncio event loop (FastAPI's), so they
    never run at the same moment and no lock is needed.
    """

    def __init__(self):
        self._data = {
            # Where
            "lat": None,
            "lon": None,
            "alt_rel_home_m": None,
            "alt_amsl_m": None,
            # How it moves and how it is tilted
            "vel_north_m_s": None,
            "vel_east_m_s": None,
            "vel_down_m_s": None,
            "roll_deg": None,
            "pitch_deg": None,
            "yaw_deg": None,
            # The autopilot's own clock (seconds since it started)
            # for the latest attitude message
            "drone_time_s": None,
            # Drone state
            "battery_pct": None,
            "battery_v": None,
            "flight_mode": None,
            "armed": None,
        }

        # When the last position arrived (time.time())
        # A position update is how the drone counts as "alive"
        self._last_position_time = None

        # Before its GPS is ready, the simulator sends 0,0 as
        # its position. That is not a real position yet
        self._has_fix = False

        # Past telemetry, oldest first: (arrival time, copy of _data),
        # one entry per position update
        self._history = deque()

        # Set when the telemetry receiver failed, cleared when it reconnects
        self.error: Exception | None = None

        # The MAVSDK object of the current connection, None while not connected
        # The SENTINEL endpoints use it to switch signing on and off
        self.mavsdk = None

        # The active session's key, None without a session
        # Kept here so every new MAVSDK connection can switch signing on again
        self.signing_key: bytes | None = None

    def update(self, **fields):
        """
        Store new values, e.g. update(lat=55.76, lon=12.38).

        Ignored without an active session (no signing key): only telemetry from an
        authenticated drone counts, so unsigned messages between flights change nothing
        """

        if self.signing_key is None:
            return

        self._data.update(fields)

        if "lat" in fields:
            self._last_position_time = time.time()
            self._has_fix = not (fields["lat"] == 0 and fields["lon"] == 0)

            # Save a snapshot of all fields with its arrival time
            self._history.append((self._last_position_time, dict(self._data)))

            # Drop entries older than HISTORY_S. The oldest are at the front
            while self._history[0][0] < self._last_position_time - HISTORY_S:
                self._history.popleft()

    def link_status(self) -> LinkStatus:
        """
        How healthy the telemetry link is right now.

        ERROR    the telemetry receiver failed
        NO LINK  no position has ever arrived
        STALE    the last position is older than STALE_AFTER_S
        NO FIX   positions arrive, but the GPS is not ready yet
        OK       everything is fine
        """

        if self.error is not None:
            return LinkStatus.ERROR

        if self._last_position_time is None:
            return LinkStatus.NO_LINK

        if time.time() - self._last_position_time > STALE_AFTER_S:
            return LinkStatus.STALE

        if not self._has_fix:
            return LinkStatus.NO_FIX

        return LinkStatus.OK

    def snapshot(self):
        """
        Return a copy of all fields, plus the link status,
        the ground speed and when the last position arrived.
        """

        data: dict[str, Any] = dict(self._data)

        data["link_status"] = self.link_status().value

        # Ground speed from the north and east velocity,
        # using Pythagoras
        north = data["vel_north_m_s"]
        east = data["vel_east_m_s"]

        if north is not None and east is not None:
            data["ground_speed_m_s"] = (north**2 + east**2) ** 0.5
        else:
            data["ground_speed_m_s"] = None

        if self._last_position_time is not None:
            data["last_position_utc"] = datetime.fromtimestamp(
                self._last_position_time,
                timezone.utc,
            ).isoformat()
        else:
            data["last_position_utc"] = None

        # Round the numbers before they are sent out
        # The stored values (self._data) stay unrounded, so later
        # calculations can still use full precision
        for key, value in data.items():
            if isinstance(value, float):
                if key in ("lat", "lon"):
                    data[key] = round(value, COORDINATE_DECIMALS)
                else:
                    data[key] = round(value, OTHER_DECIMALS)

        return data

    def position_at(self, x):
        """
        Find the history entry closest to time x (time.time() value).

        Returns (data, distance_s):
        data        the entry's copy of all fields, or None if the
                    closest entry is more than STALE_AFTER_S away
        distance_s  seconds between x and that entry, or None if
                    the history is empty
        """

        if not self._history:
            return None, None

        # Binary search by entry time: index of the first entry at or after x
        i = bisect.bisect_left(self._history, x, key=lambda entry: entry[0])

        # The closest entry is the one just before or just after x
        neighbours = [
            self._history[j] for j in (i - 1, i) if 0 <= j < len(self._history)
        ]
        entry_time, data = min(neighbours, key=lambda entry: abs(entry[0] - x))
        distance_s = float(abs(entry_time - x))

        # Too far away: the drone may have moved a lot in between
        if distance_s > STALE_AFTER_S:
            return None, distance_s

        return data, distance_s


async def receive_telemetry(state: TelemetryState, connection_url: str):
    """
    Connect to the drone's autopilot and copy every telemetry
    update into `state`, until the connection fails.
    """

    # We identify ourselves to the drone as a ground station
    config = Configuration.create_with_component_type(ComponentType.GROUND_STATION)

    # "async with" shuts MAVSDK down cleanly when the block ends,
    # also when it ends with an error
    async with Mavsdk(config) as mavsdk:
        state.mavsdk = mavsdk
        try:
            # A session may already be active (e.g. after a reconnect): sign from the start
            if state.signing_key is not None:
                await mavsdk.enable_signing(state.signing_key)

            await mavsdk.add_any_connection(connection_url)
            log.info("waiting for drone telemetry")

            # Wait until an autopilot sends its heartbeat
            # This way the Core can start before the drone
            system = None
            while system is None:
                system = await mavsdk.first_autopilot(timeout_s=5.0)

            log.info("drone telemetry connected")
            state.error = None

            telemetry = TelemetryAsync(system)

            async def request_rates():
                # Ask the autopilot for 10 updates per second
                # Runs next to the subscriptions below, so a slow or
                # unanswered request never delays the data
                for set_rate in (
                    telemetry.set_rate_position,
                    telemetry.set_rate_velocity_ned,
                    telemetry.set_rate_attitude_euler,
                    # Without a request, the battery only arrives with the about 15s after the position
                    telemetry.set_rate_battery,
                ):
                    try:
                        await set_rate(TELEMETRY_RATE_HZ)
                    except TelemetryError as exc:
                        log.warning(
                            "could not set telemetry rate; using autopilot default",
                            extra={"ctx": {"error": str(exc)}},
                        )

            # One small loop per kind of telemetry. Each waits for
            # new values and stores them

            async def position():
                async for p in telemetry.subscribe_position():
                    state.update(
                        lat=p.latitude_deg,
                        lon=p.longitude_deg,
                        alt_rel_home_m=p.relative_altitude_m,
                        alt_amsl_m=p.absolute_altitude_m,
                    )

            async def attitude():
                # timestamp_us is the autopilot's own clock: when the
                # drone measured this attitude
                #
                # yaw_deg is also the drone's heading (where the nose
                # points), from -180 to 180 degrees
                async for a in telemetry.subscribe_attitude_euler():
                    state.update(
                        roll_deg=a.roll_deg,
                        pitch_deg=a.pitch_deg,
                        yaw_deg=a.yaw_deg,
                        drone_time_s=a.timestamp_us / 1e6,
                    )

            async def velocity():
                async for v in telemetry.subscribe_velocity_ned():
                    state.update(
                        vel_north_m_s=v.north_m_s,
                        vel_east_m_s=v.east_m_s,
                        vel_down_m_s=v.down_m_s,
                    )

            async def battery():
                async for b in telemetry.subscribe_battery():
                    state.update(
                        battery_pct=b.remaining_percent,
                        battery_v=b.voltage_v,
                    )

            async def flight_mode():
                async for mode in telemetry.subscribe_flight_mode():
                    state.update(flight_mode=mode.name)

            async def armed():
                async for is_armed in telemetry.subscribe_armed():
                    state.update(armed=is_armed)

            # Run all loops at the same time, until one of them fails
            await asyncio.gather(
                request_rates(),
                position(),
                attitude(),
                velocity(),
                battery(),
                flight_mode(),
                armed(),
            )
        finally:
            state.mavsdk = None


async def run_telemetry_forever(state: TelemetryState):
    """
    Keep the telemetry receiver running for as long as the Core runs.

    If it fails, remember the error (the link shows as ERROR),
    wait a moment and connect again.
    """

    while True:
        try:
            await receive_telemetry(state, TELEMETRY_CONNECTION_URL)

        except asyncio.CancelledError:
            # The Core is shutting down: stop quietly
            raise

        except Exception as exc:
            state.error = exc
            log.warning(
                "telemetry receiver failed; retrying",
                extra={
                    "ctx": {
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        "retry_after_s": RETRY_AFTER_S,
                    }
                },
            )

        await asyncio.sleep(RETRY_AFTER_S)
