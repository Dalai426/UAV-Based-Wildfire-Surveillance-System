import os
import sqlite3
import time

# Database configuration
DATABASE_PATH = os.environ["DATABASE_PATH"]

# A session ends at the latest this long after the handshake, even without a revoke
# Longer than any flight: a Mavic Air's battery lasts about 20 minutes
SESSION_MAX_AGE_S = 30 * 60


def oldest_valid_start():
    """
    Sessions created before this time (time.time()) have expired
    """
    return int(time.time()) - SESSION_MAX_AGE_S


def get_connection():
    connection = sqlite3.connect(DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def initialise_sentinel_database():
    with get_connection() as conn:
        # We can add flight plan, and mission id
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sentinel_flights (
                drone_id TEXT PRIMARY KEY,
                session_key BLOB NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at INTEGER NOT NULL
            )
        """)
        conn.commit()


def save_flight_session(drone_id: str, session_key: bytes):
    created_at = int(time.time())
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO sentinel_flights (
                drone_id,
                session_key,
                status,
                created_at
            )
            VALUES (?, ?, 'active', ?)
            ON CONFLICT(drone_id) DO UPDATE SET
                session_key = excluded.session_key,
                status = 'active',
                created_at = excluded.created_at
            """,
            (
                drone_id,
                session_key,
                created_at,
            ),
        )
        conn.commit()


def get_active_flight(drone_id: str):
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT *
            FROM sentinel_flights
            WHERE drone_id = ?
              AND status = 'active'
              AND created_at >= ?
            """,
            (drone_id, oldest_valid_start()),
        ).fetchone()

    if row is None:
        return None

    return {
        "drone_id": row["drone_id"],
        "session_key": row["session_key"],
        "created_at": row["created_at"],
    }


def revoke_flight_session(drone_id: str, localStorage: bool = True):
    with get_connection() as conn:
        if localStorage:
            # Retain the record for audit purposes.
            conn.execute(
                """
                UPDATE sentinel_flights
                SET status = 'revoked'
                WHERE drone_id = ?
                """,
                (drone_id,),
            )
        else:
            # Permanently delete the session record.
            conn.execute(
                """
                DELETE FROM sentinel_flights
                WHERE drone_id = ?
                """,
                (drone_id,),
            )

        conn.commit()


def expire_old_sessions():
    """
    Mark active sessions older than SESSION_MAX_AGE_S as expired, e.g. after a crash
    or an aborted flight that never revoked. The row is kept, like a revoked one

    Returns the drone IDs whose session expired
    """
    with get_connection() as conn:
        rows = conn.execute(
            """
            UPDATE sentinel_flights
            SET status = 'expired'
            WHERE status = 'active'
              AND created_at < ?
            RETURNING drone_id
            """,
            (oldest_valid_start(),),
        ).fetchall()
        conn.commit()
    return [row["drone_id"] for row in rows]


def session_key_is_active(session_key: bytes) -> bool:
    """
    Whether this key still belongs to an active, unexpired session
    """
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT 1
            FROM sentinel_flights
            WHERE session_key = ?
              AND status = 'active'
              AND created_at >= ?
            """,
            (session_key, oldest_valid_start()),
        ).fetchone()
    return row is not None
