import time

import pytest

from tests.shared import (
    DRONE_DIR,
    GS_DIR,
    NEUTRAL_CLIP,
    compose,
    wait_for_camera_stream,
    wait_for_core,
)


@pytest.fixture(scope="module")
def local_stack():
    compose(GS_DIR, "up", "-d", "media-server", "ground-station-core", "gateway")
    wait_for_core()


@pytest.fixture(scope="module")
def flying_drone(local_stack):
    compose(GS_DIR, "stop", "inference-service", "cloud-sync")
    compose(DRONE_DIR, "up", "-d", env={"VIDEO_FILE": NEUTRAL_CLIP})
    try:
        wait_for_camera_stream()
        time.sleep(10)
        yield
    finally:
        compose(DRONE_DIR, "down")
