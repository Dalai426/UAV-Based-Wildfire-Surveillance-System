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

BUCKET = "drone-surveillance-system-eu-north-1-s3"

session = boto3.Session(
    profile_name="ce1-group-ds",
    region_name="eu-north-1",
)

s3 = session.client(
    "s3",
    config=Config(
        signature_version="s3v4",
        connect_timeout=2,
        read_timeout=3,
        retries={"max_attempts": 1},
    ),
)

print(s3.meta.endpoint_url)


def check_footage(event_ids):

    uploaded = []
    missing = []
    encrypted = []

    for event_id in event_ids:

        try:
            response = s3.list_objects_v2(
                Bucket=BUCKET,
                Prefix=f"{event_id}/",
            )

            videos = [
                obj["Key"]
                for obj in response.get("Contents", [])
                if obj["Key"].endswith(".mp4")
            ]

            for key in videos:
                metadata = s3.head_object(
                    Bucket=BUCKET,
                    Key=key,
                )
                encryption = metadata.get("ServerSideEncryption")
                if encryption == "AES256":
                    encrypted.append(event_id)
            if videos:
                uploaded.append(event_id)
            else:
                missing.append(event_id)

        except Exception as error:
            print(f"S3 check failed for {event_id}: {error}")
            missing.append(event_id)

    print("\n========== S3 FOOTAGE VERIFICATION ==========")
    print(f"Events checked:       {len(event_ids)}")
    print(f"Footage uploaded:     {len(uploaded)}")
    print(f"Footage missing:      {len(missing)}")
    print(f"Footage encrypted:    {len(encrypted)}")

    if missing:
        print("\nEvents without footage:")
        for event_id in missing:
            print(event_id)

    print("============================================")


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
    with open("evaluation_events.json", "r") as file:
        events = json.load(file)
    generated_ids = {event["generated_id"] for event in events}
    compare_events(generated_ids)
    check_footage(generated_ids)
