"""Loading and recording the values a clinician adds to a device reading."""
from typing import Any, Iterable, Optional

from psycopg import Connection

from app.domain.readings import completion_json, serialize_reading
from app.errors import conflict, not_found
from app.services.audit import audit


def load_for(conn: Connection, reading_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    ids = [str(reading_id) for reading_id in reading_ids]
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM reading_completions WHERE reading_id = ANY(%s)", (ids,))
        rows = cur.fetchall()
    return {str(row["reading_id"]): row for row in rows}


def load_one(conn: Connection, reading_id: str) -> Optional[dict[str, Any]]:
    return load_for(conn, [reading_id]).get(str(reading_id))


def serialize_many(conn: Connection, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    completions = load_for(conn, [row["id"] for row in rows])
    return [serialize_reading(row, completions.get(str(row["id"]))) for row in rows]


def record(
    conn: Connection,
    *,
    reading: dict[str, Any],
    payload: Any,
    user: dict[str, Any],
    ip: Optional[str] = None,
) -> dict[str, Any]:
    """Store a completion for a reading that left blood pressure or temperature empty.

    A completion never rewrites the reading and never replaces a measured value, so
    a reading that already carries blood pressure is refused instead of overwritten.
    """
    if reading.get("source") == "manual":
        raise conflict("This reading was entered by hand; edit it in a new reading instead")
    if reading.get("systolic_bp") is not None or reading.get("diastolic_bp") is not None:
        raise conflict("This reading already carries a blood pressure")
    if load_one(conn, str(reading["id"])) is not None:
        raise conflict("This reading already has a completion")

    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO reading_completions
                 (reading_id, systolic_bp, diastolic_bp, temperature_c, temperature_source,
                  notes, entered_by)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *""",
            (
                reading["id"],
                payload.systolic_bp,
                payload.diastolic_bp,
                payload.temperature_c,
                payload.temperature_source if payload.temperature_c is not None else None,
                payload.notes,
                user["id"],
            ),
        )
        completion = cur.fetchone()

    audit(
        conn,
        action="reading.completed",
        actor_user_id=str(user["id"]),
        entity_type="reading",
        entity_id=str(reading["id"]),
        metadata={
            "patient_id": str(reading["patient_id"]),
            "fields": [key for key, value in completion_json(completion).items() if value is not None],
        },
        ip=ip,
    )
    return completion
