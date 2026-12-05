"""Who may see which patient record."""
from typing import Any, Optional

from psycopg import Connection

from app.errors import forbidden, not_found


def get_patient_or_404(conn: Connection, patient_id: str) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM patients WHERE id = %s", (patient_id,))
        row = cur.fetchone()
    if row is None:
        raise not_found("Patient not found")
    return row


def get_patient_for_user(conn: Connection, patient_id: str, user: dict[str, Any]) -> dict[str, Any]:
    """Patients may only read their own record; staff may read any."""
    patient = get_patient_or_404(conn, patient_id)
    if user["role"] == "patient" and str(patient.get("user_id")) != str(user["id"]):
        raise forbidden("You can only access your own patient record")
    return patient


def can_write_clinical(user: dict[str, Any]) -> bool:
    return user["role"] in ("admin", "physio")


def is_staff(user: Optional[dict[str, Any]]) -> bool:
    return bool(user) and user["role"] in ("admin", "physio")
