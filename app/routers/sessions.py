from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from psycopg import Connection

from app.db import get_conn
from app.deps import client_ip, require_roles, session_json
from app.errors import not_found
from app.schemas import SessionCreateIn, SessionUpdateIn
from app.services.access import get_patient_for_user, get_patient_or_404
from app.services.agent import run_agent
from app.services.audit import audit
from app.services.reports import create_report, report_json

router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.post("", status_code=201)
def create_session(
    payload: SessionCreateIn,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio")),
    conn: Connection = Depends(get_conn),
):
    patient = get_patient_or_404(conn, payload.patient_id)
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO sessions (patient_id, therapist_id, started_at, exercise, notes)
               VALUES (%s, %s, %s, %s, %s) RETURNING *""",
            (
                patient["id"],
                user["id"],
                payload.started_at or datetime.now(timezone.utc),
                payload.exercise,
                payload.notes,
            ),
        )
        row = cur.fetchone()
    audit(
        conn,
        action="session.created",
        actor_user_id=str(user["id"]),
        entity_type="session",
        entity_id=str(row["id"]),
        metadata={"patient_id": str(patient["id"])},
        ip=client_ip(request),
    )
    return session_json(row)


@router.get("/{session_id}")
def read_session(
    session_id: str,
    user: dict = Depends(require_roles("admin", "physio", "patient")),
    conn: Connection = Depends(get_conn),
):
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM sessions WHERE id = %s", (session_id,))
        row = cur.fetchone()
    if row is None:
        raise not_found("Session not found")
    get_patient_for_user(conn, str(row["patient_id"]), user)
    return session_json(row)


@router.patch("/{session_id}")
def update_session(
    session_id: str,
    payload: SessionUpdateIn,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio")),
    conn: Connection = Depends(get_conn),
):
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM sessions WHERE id = %s", (session_id,))
        previous = cur.fetchone()
    if previous is None:
        raise not_found("Session not found")

    sets, params = [], []
    for field in ("ended_at", "exercise", "reps", "pain_score", "notes"):
        if field in payload.model_fields_set:
            sets.append(f"{field} = %s")
            params.append(getattr(payload, field))
    params.append(session_id)
    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE sessions SET {', '.join(sets)}, updated_at = now() WHERE id = %s RETURNING *",
            params,
        )
        row = cur.fetchone()
    if row is None:
        raise not_found("Session not found")
    audit(
        conn,
        action="session.updated",
        actor_user_id=str(user["id"]),
        entity_type="session",
        entity_id=str(session_id),
        metadata={"fields": sorted(payload.model_fields_set)},
        ip=client_ip(request),
    )
    result = session_json(row)
    # Closing a session is the trigger the agent was designed around: it reviews
    # what the session and the readings around it amount to and drafts what follows.
    closing = (
        "ended_at" in payload.model_fields_set
        and payload.ended_at is not None
        and previous["ended_at"] is None
    )
    if closing:
        agent_run = run_agent(
            conn,
            patient_id=str(row["patient_id"]),
            trigger="session_close",
            session_id=str(row["id"]),
            user=user,
            ip=client_ip(request),
        )
        result["agent_run"] = agent_run
        result["agent_run_id"] = agent_run["id"]
    return result


@router.post("/{session_id}/report", status_code=201)
def generate_session_report(
    session_id: str,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio")),
    conn: Connection = Depends(get_conn),
):
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM sessions WHERE id = %s", (session_id,))
        session = cur.fetchone()
    if session is None:
        raise not_found("Session not found")
    row = create_report(
        conn,
        patient_id=str(session["patient_id"]),
        session_id=session_id,
        period_start=None,
        period_end=None,
        notes=session["notes"],
        user=user,
        ip=client_ip(request),
    )
    return report_json(row)
