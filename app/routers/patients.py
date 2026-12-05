from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from psycopg import Connection

from app.db import get_conn
from app.deps import client_ip, pagination, patient_json, require_roles, session_json
from app.errors import not_found
from app.schemas import PatientCreateIn, PatientUpdateIn
from app.services.access import get_patient_for_user
from app.services.audit import audit

router = APIRouter(prefix="/patients", tags=["patients"])


@router.get("")
def list_patients(
    q: Optional[str] = Query(None, max_length=200),
    include_archived: bool = Query(False),
    page: dict = Depends(pagination),
    user: dict = Depends(require_roles("admin", "physio", "patient")),
    conn: Connection = Depends(get_conn),
):
    if user["role"] == "patient":
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM patients WHERE user_id = %s", (user["id"],))
            rows = cur.fetchall()
        return {"items": [patient_json(r) for r in rows], "count": len(rows), "limit": page["limit"], "offset": page["offset"]}

    where, params = [], []
    if not include_archived:
        where.append("archived_at IS NULL")
    if q:
        params.append(f"%{q}%")
        where.append("full_name ILIKE %s")
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    with conn.cursor() as cur:
        cur.execute(f"SELECT count(*) AS total FROM patients {where_sql}", params)
        total = cur.fetchone()["total"]
        cur.execute(
            f"SELECT * FROM patients {where_sql} ORDER BY created_at DESC LIMIT %s OFFSET %s",
            params + [page["limit"], page["offset"]],
        )
        rows = cur.fetchall()
    return {
        "items": [patient_json(r) for r in rows],
        "count": len(rows),
        "total": total,
        "limit": page["limit"],
        "offset": page["offset"],
    }


@router.post("", status_code=201)
def create_patient(
    payload: PatientCreateIn,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio")),
    conn: Connection = Depends(get_conn),
):
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO patients
                 (full_name, date_of_birth, sex, height_cm, weight_kg, primary_condition, notes, user_id, created_by)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
            (
                payload.full_name,
                payload.date_of_birth,
                payload.sex,
                payload.height_cm,
                payload.weight_kg,
                payload.primary_condition,
                payload.notes,
                payload.user_id,
                user["id"],
            ),
        )
        row = cur.fetchone()
    audit(
        conn,
        action="patient.created",
        actor_user_id=str(user["id"]),
        entity_type="patient",
        entity_id=str(row["id"]),
        ip=client_ip(request),
    )
    return patient_json(row)


@router.get("/{patient_id}")
def read_patient(
    patient_id: str,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio", "patient")),
    conn: Connection = Depends(get_conn),
):
    patient = get_patient_for_user(conn, patient_id, user)
    audit(
        conn,
        action="patient.read",
        actor_user_id=str(user["id"]),
        entity_type="patient",
        entity_id=patient_id,
        ip=client_ip(request),
    )
    return patient_json(patient)


@router.patch("/{patient_id}")
def update_patient(
    patient_id: str,
    payload: PatientUpdateIn,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio")),
    conn: Connection = Depends(get_conn),
):
    sets, params = [], []
    for field in ("full_name", "date_of_birth", "sex", "height_cm", "weight_kg", "primary_condition", "notes", "user_id"):
        value = getattr(payload, field)
        if value is not None or field in payload.model_fields_set:
            sets.append(f"{field} = %s")
            params.append(value)
    params.append(patient_id)
    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE patients SET {', '.join(sets)}, updated_at = now() WHERE id = %s RETURNING *",
            params,
        )
        row = cur.fetchone()
    if row is None:
        raise not_found("Patient not found")
    audit(
        conn,
        action="patient.updated",
        actor_user_id=str(user["id"]),
        entity_type="patient",
        entity_id=patient_id,
        metadata={"fields": sorted(payload.model_fields_set)},
        ip=client_ip(request),
    )
    return patient_json(row)


@router.delete("/{patient_id}")
def archive_patient(
    patient_id: str,
    request: Request,
    user: dict = Depends(require_roles("admin")),
    conn: Connection = Depends(get_conn),
):
    with conn.cursor() as cur:
        cur.execute(
            """UPDATE patients SET archived_at = now(), updated_at = now()
               WHERE id = %s AND archived_at IS NULL RETURNING id""",
            (patient_id,),
        )
        row = cur.fetchone()
    if row is None:
        raise not_found("Patient not found or already archived")
    audit(
        conn,
        action="patient.archived",
        actor_user_id=str(user["id"]),
        entity_type="patient",
        entity_id=patient_id,
        ip=client_ip(request),
    )
    return {"ok": True, "id": patient_id, "archived": True}


@router.get("/{patient_id}/sessions")
def list_patient_sessions(
    patient_id: str,
    page: dict = Depends(pagination),
    user: dict = Depends(require_roles("admin", "physio", "patient")),
    conn: Connection = Depends(get_conn),
):
    patient = get_patient_for_user(conn, patient_id, user)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM sessions WHERE patient_id = %s ORDER BY started_at DESC LIMIT %s OFFSET %s",
            (patient["id"], page["limit"], page["offset"]),
        )
        rows = cur.fetchall()
    return {
        "items": [session_json(r) for r in rows],
        "count": len(rows),
        "limit": page["limit"],
        "offset": page["offset"],
    }
