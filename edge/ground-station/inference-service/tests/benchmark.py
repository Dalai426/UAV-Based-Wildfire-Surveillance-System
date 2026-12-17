import os
import statistics
import time
import cv2
from inference import CustomModel

VIDEO_PATH = "/home/leon/Documents/UniCPH/1SemesterProject/UAV-Based-Wildfire-Surveillance-System/edge/drone/videos/zenmuse.mp4"
WARMUP_FRAMES = 20
MEASURE_FRAMES = 400

net = CustomModel(weights_path="/home/leon/Documents/UniCPH/1SemesterProject/UAV-Based-Wildfire-Surveillance-System/edge/ground-station/models/mobilenet_v2_flame3.pth")
cap = cv2.VideoCapture(VIDEO_PATH)

decode_ms, predict_ms, total_ms = [], [], []
failures = 0
processed = 0

while processed < WARMUP_FRAMES + MEASURE_FRAMES:
    t0 = time.perf_counter()
    ret, frame = cap.read()
    t1 = time.perf_counter()
    if not ret:
        if processed == 0:
            raise RuntimeError(f"Could not read any frames from {VIDEO_PATH}")
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        failures += 1
        continue

    net.predict(frame)
    t2 = time.perf_counter()

    if processed >= WARMUP_FRAMES:
        decode_ms.append((t1 - t0) * 1000)
        predict_ms.append((t2 - t1) * 1000)
        total_ms.append((t2 - t0) * 1000)
    processed += 1

cap.release()

def report(label, values):
    s = sorted(values)
    p = lambda q: s[min(len(s) - 1, int(q * len(s)))]
    print(
        f"{label:8s} | mean={statistics.mean(s):6.1f} ms | "
        f"p50={p(0.50):6.1f} | p95={p(0.95):6.1f} | p99={p(0.99):6.1f} | max={s[-1]:6.1f}"
    )

print(f"Measured {len(total_ms)} frames (warmup={WARMUP_FRAMES}, loop/read misses={failures})")
print(f"Uncapped throughput: {1000.0 / statistics.mean(total_ms):.2f} FPS")