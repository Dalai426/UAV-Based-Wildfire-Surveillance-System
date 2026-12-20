import requests
import uuid
import time
import socket
import subprocess
import json
from datetime import datetime, timezone
from pathlib import Path

# Configuration
CORE_URL = "http://localhost:8080/events"

TOTAL_EVENTS = 100
BUFFERED_EVENTS = 50

EVENT_LOG = "evaluation_events.json"
FIREWALL_CHAIN = "DOCKER-USER"

import socket
import subprocess


def set_url_block(block, domains=None):
    anchor = "com.apple/evaluation"
    table_name = "blocked_urls"

    if block:
        if not domains:
            raise ValueError("Provide at least one domain.")

        ips = set()

        for domain in domains:
            clean_domain = (
                domain.replace("https://", "")
                .replace("http://", "")
                .split("/")[0]
                .split(":")[0]
            )

            try:
                for info in socket.getaddrinfo(clean_domain, None):
                    ips.add(info[4][0])

            except socket.gaierror:
                print(f"Warning: Could not resolve {clean_domain}")

        if not ips:
            raise RuntimeError("No IP addresses resolved.")

        ip_list = ", ".join(sorted(ips))

        rule = f"""
table <{table_name}> persist {{ {ip_list} }}
block drop out quick from any to <{table_name}>
"""

        subprocess.run(
            ["sudo", "pfctl", "-a", anchor, "-f", "-"],
            input=rule,
            text=True,
            check=True,
        )

        subprocess.run(
            ["sudo", "pfctl", "-E"],
            check=False,
        )

        print(f"Blocked domains: {domains}")
        print(f"Resolved IPs: {ip_list}")

    else:
        subprocess.run(
            ["sudo", "pfctl", "-a", anchor, "-F", "all"],
            check=True,
        )

        print("Cloud connectivity restored.")


def generate_event(index):
    return {
        "event_id": str(uuid.uuid4()),
        "detection_time": datetime.now(timezone.utc).isoformat(),
        "confidence_percent": 85.0,
        "test_event_number": index,
    }


def send_event(event):
    try:
        response = requests.post(CORE_URL, json=event, timeout=10)
        print(f"Event {event['test_event_number']}: " f"HTTP {response.status_code}")
        resp = response.json()
        print("Response:", resp)
        return resp

    except requests.RequestException as error:
        print(f"Event submission failed: {error}")


def generate_events(start, count, events):
    for i in range(start, start + count):
        event = generate_event(i)
        resp = send_event(event)
        event["generated_id"] = resp.get("event_id") if resp else None
        events.append(event)


urls_to_block = [
    "https://3bs1n2thya.execute-api.eu-north-1.amazonaws.com",
    "https://s3.eu-north-1.amazonaws.com",
]


def main():

    events = []
    # PHASE 1: Generate 60 buffered events
    print("\n=== PHASE 1: NETWORK DISCONNECTED ===")
    set_url_block(block=True, domains=urls_to_block)
    try:
        generate_events(1, BUFFERED_EVENTS, events)
        print("Waiting...")
        time.sleep(20)
        print("Continuing...")
    finally:
        # PHASE 2: Restore cloud connectivity
        print("\n=== PHASE 2: NETWORK CONNECTED ===")
        set_url_block(block=False, domains=urls_to_block)

    # Save generated event IDs
    with open(EVENT_LOG, "w") as file:
        json.dump(events, file, indent=4)

    print("\n=== EVALUATION COMPLETED ===")
    print(f"Total generated: {len(events)}")
    print(f"Buffered events: {BUFFERED_EVENTS}")
    print(f"Event log: {EVENT_LOG}")


if __name__ == "__main__":
    main()
