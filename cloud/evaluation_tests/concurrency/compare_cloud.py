import json
import os
import psycopg2
from collections import Counter
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise ValueError("DATABASE_URL is not configured")

connection = psycopg2.connect(DATABASE_URL)


import boto3
from botocore.config import Config


def compare_events(generated_ids):
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT gs_event_id::text
                FROM wildfire_detections;
            """)

            cloud_ids = [row[0] for row in cursor.fetchall()]

    finally:
        connection.close()

    cloud_id_set = set(cloud_ids)

    # Compare
    received = generated_ids & cloud_id_set
    missing = generated_ids - cloud_id_set

    # Count duplicate records
    duplicates = sum(count - 1 for count in Counter(cloud_ids).values() if count > 1)

    loss_percentage = len(missing) / len(generated_ids) * 100 if generated_ids else 0

    print("\n=== CLOUD EVENT COMPARISON ===")
    print(f"Generated events: {len(generated_ids)}")
    print(f"Cloud received:   {len(received)}")
    print(f"Missing events:   {len(missing)}")
    print(f"Duplicate records: {duplicates}")
    print(f"Data loss:        {loss_percentage:.2f}%")

    if missing:
        print("\nMissing event IDs:")
        for event_id in sorted(missing):
            print(event_id)


if __name__ == "__main__":
    # Load generated events
    with open("./results/event_ids_TEST160.json", "r") as file:
        events = json.load(file)
    generated_ids = set(events)
    compare_events(generated_ids)
