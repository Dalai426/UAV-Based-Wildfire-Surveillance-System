import os
import json
import uuid
import threading
from datetime import datetime, timezone

import gevent
from gevent.event import Event

from locust import HttpUser, task, constant
from requests_aws4auth import AWS4Auth
from gevent.lock import Semaphore
from dotenv import load_dotenv

load_dotenv()

RUN_ID = os.getenv("RUN_ID", "test-40")
TARGET_USERS = int(os.getenv("TARGET_USERS", "40"))

REGION = "eu-north-1"
SERVICE = "execute-api"
ALERT_PATH = "/ground-station/alert"

ACCESS_KEY = os.getenv("AWS_ACCESS_KEY_ID")
SECRET_KEY = os.getenv("AWS_SECRET_ACCESS_KEY")
SESSION_TOKEN = os.getenv("AWS_SESSION_TOKEN")


if not all([ACCESS_KEY, SECRET_KEY, SESSION_TOKEN]):
    raise RuntimeError("Temporary AWS credentials are missing")


def create_auth():
    return AWS4Auth(
        ACCESS_KEY, SECRET_KEY, REGION, SERVICE, session_token=SESSION_TOKEN
    )


ids_file = f"results/event_ids_{RUN_ID}.json"


ready_event = Event()
test_done = Event()

counter_lock = Semaphore()

ready_count = 0
completed_count = 0
generated_ids = []


class GroundStationUser(HttpUser):

    wait_time = constant(0)

    def on_start(self):
        self.auth = create_auth()
        self.sent = False

    @task
    def send_detection_event(self):

        global ready_count
        global completed_count

        # Do not send more than one request per user.
        if self.sent:
            test_done.wait()
            return

        self.sent = True

        # Generate unique event ID.
        event_id = str(uuid.uuid4())

        # Save generated event ID.
        with counter_lock:

            generated_ids.append(event_id)

            ready_count += 1

            # The final user saves all IDs and releases the barrier.
            if ready_count == TARGET_USERS:

                with open(ids_file, "w") as f:
                    json.dump(generated_ids, f, indent=2)

                ready_event.set()

        # Wait until all users are ready.
        ready_event.wait(timeout=60)

        if not ready_event.is_set():
            raise RuntimeError("Synchronization barrier timed out")

        # Create payload after barrier release.
        payload = {
            "event_id": event_id,
            "ground_station_id": "GS-TEST-Dalai",
            "ground_station": {},
            "confidence_percent": 98.0,
            "detection_time": datetime.now(timezone.utc).isoformat(),
            "footage_duration": 12.5,
            "status": "active",
            "coordinates": {"longitude": 12.5700, "latitude": 55.6780},
            "drone_id": "DRONE-001",
            "drone": {"speed": 15.5, "altitude": 120.0, "battery_status": "normal"},
        }

        try:

            self.client.post(
                ALERT_PATH,
                json=payload,
                auth=self.auth,
                timeout=30,
                name="POST /ground-station/alert",
            )

        finally:

            # Count completed request attempts.
            with counter_lock:

                completed_count += 1

                all_completed = completed_count == TARGET_USERS

            # The final user finishes the experiment.
            if all_completed:

                test_done.set()

                gevent.spawn(self.environment.runner.quit)

            # Keep completed users from sending another request.
            test_done.wait()
