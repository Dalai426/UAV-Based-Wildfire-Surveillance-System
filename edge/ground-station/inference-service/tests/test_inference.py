
import sys
from pathlib import Path

# solves module problem, cannot import from inference service folder
TESTS_DIR = Path(__file__).resolve().parent        
SERVICE_DIR = TESTS_DIR.parent                     
GS_DIR = SERVICE_DIR.parent                        

sys.path.insert(0, str(SERVICE_DIR))               # finds inference.py & main.py
sys.path.insert(1, str(GS_DIR))                    # finds shared_logger/

import pytest
import torch
import torch.nn as nn
import cv2
from PIL import Image
import requests
from torchvision.transforms import v2
import inference
from inference import CustomModel
import runpy
import datetime

import logging
import shared_logger.logger
import time

pytestmark = [pytest.mark.unit, pytest.mark.black_box]

WEIGHTS_PATH = "../../models/mobilenet_v2_flame3.pth"
SAMPLE_FRAME = "sample_frame.jpg"

def test_inference_preprocessing():
    model = CustomModel(weights_path=str(WEIGHTS_PATH))
    assert model is not None

    img = model.img_transform(Image.open(SAMPLE_FRAME))
    assert img.shape == (3, 224, 224)
    assert img.dtype == torch.float32
    assert torch.isfinite(img).all()
    assert torch.all((img >= -3.0) & (img <= 3.0))

    pred = model.predict(cv2.imread(str(SAMPLE_FRAME)))
    assert pred is not None
    assert 0.0 <= pred <= 1.0

SCRIPT_PATH = SERVICE_DIR / "main.py"

class _StopTest(BaseException):
    pass


def _run_window(monkeypatch, probs, fail_after_step=None):
    prob_iter = iter(probs)
    sampled = 0
    failed_once = False
    sent_events = []

    class FakeCapture:
        def __init__(self, *args, **kwargs):
            pass

        def isOpened(self):
            return True

        def get(self, prop):
            return 30.0  # 30 // 5 == 6

        def grab(self):
            nonlocal failed_once
            if fail_after_step is not None and not failed_once and sampled == fail_after_step:
                failed_once = True
                return False
            if sampled >= len(probs):
                raise _StopTest()
            return True

        def retrieve(self):
            return True, object()

        def release(self):
            pass

    class FakeModel:
        def __init__(self, *args, **kwargs):
            pass

        def predict(self, image):
            nonlocal sampled
            sampled += 1
            return next(prob_iter)

    def fake_post(url, json=None, **kwargs):
        sent_events.append((url, json))

        class FakeResponse:
            status_code = 200
            text = '{"event_id": "test", "new_event": true}'

            def raise_for_status(self):
                pass

        return FakeResponse()

    monkeypatch.setenv("RTSP_URL", "rtsp://fake/stream")
    monkeypatch.setenv("MODEL_WEIGHTS_PATH", "unused.pth")
    monkeypatch.setattr(cv2, "VideoCapture", FakeCapture)
    monkeypatch.setattr(inference, "CustomModel", FakeModel)
    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    monkeypatch.setattr(
        shared_logger.logger,
        "setup_logger",
        lambda *args, **kwargs: logging.getLogger("test-inference"),
    )

    with pytest.raises(_StopTest):
        runpy.run_path(str(SCRIPT_PATH))

    return sent_events


def test_inference_event_window(monkeypatch):
    assert _run_window(monkeypatch, [0.90, 0.20, 0.80, 0.10, 0.10]) == []

    events = _run_window(monkeypatch, [0.10, 0.10, 0.60, 0.80, 0.90])
    assert len(events) == 1
    url, payload = events[0]
    assert url == "http://ground-station-core:8080/events"
    assert payload["confidence_percent"] == pytest.approx(60.0)
    assert datetime.datetime.fromisoformat(payload["detection_time"]).tzinfo is not None
    events = _run_window(monkeypatch, [0.55, 0.20, 0.70, 0.30, 0.90])
    assert len(events) == 1
    assert events[0][1]["confidence_percent"] == pytest.approx(55.0)

    events = _run_window(monkeypatch, [0.55, 0.20, 0.70, 0.30, 0.90, 0.10])
    assert len(events) == 1

    assert _run_window(monkeypatch, [0.50, 0.50, 0.50, 0.50, 0.50]) == []

    assert _run_window(monkeypatch, [0.90, 0.90, 0.90], fail_after_step=2) == []
