from datetime import datetime, timezone


T0 = datetime(2026, 12, 11, 8, 0, 0, tzinfo=timezone.utc)
TEL = {
    "lat": 55.767,
    "lon": 12.383,
    "vel_north_m_s": 3.0,
    "vel_east_m_s": 4.0,
    "battery_pct": 98.0,
    "alt_rel_home_m": 37.4,
}


def post(client, timestamp):
    return client.post(
        "/events",
        json={
            "detection_time": timestamp.isoformat(),
            "confidence_percent": 90.0,
        },
    )
