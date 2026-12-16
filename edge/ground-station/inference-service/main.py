import os
import time
from collections import deque
from inference import CustomModel
from datetime import datetime, timezone

import logging
from shared_logger.logger import setup_logger

os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"

import cv2
import requests

log = setup_logger(name="inference-service", level=logging.INFO)


URL = os.environ["RTSP_URL"]
# print("url: ", URL, flush=True)


net = CustomModel(weights_path=os.environ["MODEL_WEIGHTS_PATH"])

TARGET_FPS = 5

# A frame counts as fire when the model's probability is above this
FIRE_THRESHOLD = 0.5
# Fire is only reported when at least CONFIRM_MIN of the last
# CONFIRM_WINDOW predictions are above the threshold, so a single
# flickering frame does not raise an alert
CONFIRM_WINDOW = 5
CONFIRM_MIN = 3
MAX_SKIPPED_FRAMES = 10
TIMEOUT_MS = 5000

frameCount = 0
skippedFramesCount = 0

# The last predictions as (grab time, probability)
recent = deque(maxlen=CONFIRM_WINDOW)


def openStream(url):
    # With a list of settings, OpenCV also needs the backend (FFmpeg reads RTSP)
    return cv2.VideoCapture(
        url,
        cv2.CAP_FFMPEG,
        [
            cv2.CAP_PROP_OPEN_TIMEOUT_MSEC,
            TIMEOUT_MS,
            cv2.CAP_PROP_READ_TIMEOUT_MSEC,
            TIMEOUT_MS,
        ],
    )


cap = openStream(URL)
while not cap.isOpened():
    log.warning("Could not open video stream. Retrying in 5 seconds")
    time.sleep(5)
    cap = openStream(URL)

print("Stream opened:", cap.isOpened())
streamFps = cap.get(cv2.CAP_PROP_FPS)


while True:
    grabbed = cap.grab()
    # Detection time X: when this frame was read from the stream,
    # before decoding and prediction add their delay
    grabTime = datetime.now(timezone.utc)
    t_grab = time.perf_counter()

    if not grabbed:
        log.warning("Failed to capture frame")
        time.sleep(1)
        cap.release()
        cap = openStream(URL)
        # Reconnected stream may have a different FPS
        streamFps = cap.get(cv2.CAP_PROP_FPS)
        # Forget frames from before the outage, so X cannot come from them
        recent.clear()
        continue

    frameCount += 1

    if frameCount % (streamFps // TARGET_FPS) == 0:
        ret, frame = cap.retrieve()
        t_decode = time.perf_counter()
        if not ret:
            log.warning(
                "Failed to retrieve frame",
                extra={"ctx": {"skipped": skippedFramesCount}},
            )

            skippedFramesCount += 1
            if skippedFramesCount >= MAX_SKIPPED_FRAMES:
                log.error("Too many skipped frames, reconnecting")
                cap.release()
                cap = openStream(URL)
                streamFps = cap.get(cv2.CAP_PROP_FPS)
                skippedFramesCount = 0
                # Forget frames from before the outage, so X cannot come from them
                recent.clear()
            continue
        log.info("Retrieved a frame")
        skippedFramesCount = 0
        probability = net.predict(frame)
        t_end_frame_processing = time.perf_counter()

        log.info("frame processed", extra={"ctx": {
            "decode_ms": round((t_decode - t_grab) * 1000, 1),
            "predict_ms": round((t_end_frame_processing - t_decode) * 1000, 1),
            "frame_processing_ms": round((t_end_frame_processing - t_grab) * 1000, 1),
        }})
        
        # timestamp = cap.get(cv2.CAP_PROP_POS_MSEC)
        recent.append((grabTime, probability))
        fireFrames = [(t, p) for t, p in recent if p > FIRE_THRESHOLD]

        if len(fireFrames) >= CONFIRM_MIN:
            # X is the oldest fire frame in the window: when the fire was first seen
            detectionTime, confidence = fireFrames[0]
            log.info(
                "fire detected",
                extra={
                    "ctx": {
                        "frame_count": frameCount,
                        "confidence": confidence,
                        "detection_time": detectionTime.isoformat(),
                    }
                },
            )
            # Report the detection; the Core picks the clip and the drone's position at X
            payload = {
                "detection_time": detectionTime.isoformat(),
                "confidence_percent": confidence * 100,
            }
            eventContext = {
                "frame_count": frameCount,
                "detection_time": payload["detection_time"],
            }
            try:
                response = requests.post(
                    "http://ground-station-core:8080/events",
                    json=payload,
                    timeout=5,
                )
                response.raise_for_status()
                log.info(
                    "event details",
                    extra={
                        "ctx": {"status": response.status_code, "text": response.text}
                    },
                )
            except requests.exceptions.Timeout:
                log.warning("Timed out sending event", extra={"ctx": eventContext})
            except requests.exceptions.ConnectionError:
                log.warning("Ground station unreachable", extra={"ctx": eventContext})
            except requests.exceptions.HTTPError as e:
                log.error(
                    "Server rejected event",
                    extra={
                        "ctx": {
                            **eventContext,
                            "status": e.response.status_code,
                            "response": e.response.text,
                        }
                    },
                )
            except requests.exceptions.RequestException:
                log.exception(
                    "Unexpected request failure",
                    extra={"ctx": eventContext},
                )


cap.release()
