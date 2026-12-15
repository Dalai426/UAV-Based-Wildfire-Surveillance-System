import csv
from pathlib import Path
from datetime import datetime, timezone
import logging
from shared_logger.logger import setup_logger
import cv2
from collections import deque

log = setup_logger(name="inference-service", level=logging.INFO)

# Save at most 500 analysed frames per startup, in a separate folder each time.
DEBUG_FRAME_LIMIT = 500
DEBUG_COLUMNS = [
    "frame_count",
    "grab_time_utc",
    "fire_probability",
    "prediction",
    "fire_votes",
    "window_size",
    "window_probabilities",
    "confirmed",
    "detection_time_utc",
    "image",
]
debug_directory = None
debug_saved = 0

try:
    debug_run_directory = Path("/data/logs/inference-frames") / datetime.now(
        timezone.utc
    ).strftime("%Y-%m-%d_%H-%M-%S_%fZ")
    debug_run_directory.mkdir(parents=True, exist_ok=True)
    with (debug_run_directory / "predictions.csv").open("w", newline="") as file:
        csv.DictWriter(file, fieldnames=DEBUG_COLUMNS).writeheader()
    debug_directory = debug_run_directory
    log.info(
        "Debug frame capture started",
        extra={
            "ctx": {
                "directory": str(debug_directory),
                "frame_limit": DEBUG_FRAME_LIMIT,
            }
        },
    )
except OSError:
    # Keep inference running if the debug files cannot be created.
    log.warning("could not start debug frame capture", exc_info=True)
# END DEBUG FRAME CAPTURE SETUP


def log_debug_frame(
    frame,
    fireFrames: list[tuple],
    probability: float,
    grabTime: datetime,
    frameCount: int,
    recent: deque,
    CONFIRM_MIN: int,
    FIRE_THRESHOLD: float,
):
    global debug_directory, debug_saved
    # BEGIN TEMPORARY FRAME CAPTURE - remove this whole block later.
    if debug_directory is not None and debug_saved < DEBUG_FRAME_LIMIT:
        try:
            debug_confirmed = len(fireFrames) >= CONFIRM_MIN
            debug_prediction = "FIRE" if probability > FIRE_THRESHOLD else "NO FIRE"
            debug_filename = f"frame_{frameCount:08d}.jpg"

            # Annotate a copy so the original frame stays unchanged.
            debug_frame = frame.copy()
            debug_colour = (0, 0, 255) if debug_confirmed else (0, 200, 0)
            cv2.putText(
                debug_frame,
                f"{grabTime:%H:%M:%S.%f} UTC | frame {frameCount} | "
                f"{debug_prediction} {probability:.1%}",
                (20, 35),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                debug_colour,
                2,
            )
            cv2.putText(
                debug_frame,
                f"Fire votes: {len(fireFrames)}/{len(recent)} | "
                f"Confirmed: {debug_confirmed}",
                (20, 65),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                debug_colour,
                2,
            )
            if not cv2.imwrite(str(debug_directory / debug_filename), debug_frame):
                raise OSError("could not save the debug frame")

            # Save the exact score and votes used by the live detector.
            debug_record = {
                "frame_count": frameCount,
                "grab_time_utc": grabTime.isoformat(),
                "fire_probability": probability,
                "prediction": debug_prediction,
                "fire_votes": len(fireFrames),
                "window_size": len(recent),
                "window_probabilities": [p for _, p in recent],
                "confirmed": debug_confirmed,
                "detection_time_utc": (
                    fireFrames[0][0].isoformat() if debug_confirmed else ""
                ),
                "image": debug_filename,
            }
            # Close after each row so results are saved even if the service stops.
            with (debug_directory / "predictions.csv").open("a", newline="") as file:
                csv.DictWriter(file, fieldnames=DEBUG_COLUMNS).writerow(debug_record)
            debug_saved += 1
            log.info("frame prediction", extra={"ctx": debug_record})

            if debug_saved == DEBUG_FRAME_LIMIT:
                log.info(
                    "temporary frame capture finished",
                    extra={
                        "ctx": {
                            "directory": str(debug_directory),
                            "saved_frames": debug_saved,
                        }
                    },
                )
        except (OSError, cv2.error):
            # Stop capturing debug files after a write error; keep detecting fire.
            log.warning(
                "temporary frame capture stopped after a write error", exc_info=True
            )
            debug_directory = None
