from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Request
from psycopg import Connection
from psycopg.types.json import Jsonb

from app.db import get_conn
from app.deps import client_ip, pagination, require_roles
from app.domain.readings import build_quality_flags, merge_completion, serialize_reading
from app.domain.triage import compute_triage
from app.errors import not_found
from app.schemas import ManualReadingIn, ReadingCompletionIn
from app.services.access import get_patient_for_user, get_patient_or_404
from app.services.audit import audit
from app.services.agent import run_agent
from app.services.model_boundary import model_status
from app.services.reading_completions import load_for as load_completions
from app.services.reading_completions import record as record_completion
from app.services.reading_completions import serialize_many as serialize_readings

router = APIRouter(tags=["readings"])


def load_reading(conn: Connection, reading_id: str) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM readings WHERE id = %s", (reading_id,))
        row = cur.fetchone()
    if row is None:
        raise not_found("Reading not found")
    return row


def reading_for_user(conn: Connection, reading_id: str, user: dict) -> dict[str, Any]:
    reading = load_reading(conn, reading_id)
    get_patient_for_user(conn, str(reading["patient_id"]), user)
    return reading


@router.get("/patients/{patient_id}/readings")
def list_readings(
    patient_id: str,
    page: dict = Depends(pagination),
    user: dict = Depends(require_roles("admin", "physio", "patient")),
    conn: Connection = Depends(get_conn),
):
    patient = get_patient_for_user(conn, patient_id, user)
    where = ["patient_id = %s"]
    params: list[Any] = [patient["id"]]
    if page["from"]:
        where.append("recorded_at >= %s")
        params.append(page["from"])
    if page["to"]:
        where.append("recorded_at <= %s")
        params.append(page["to"])
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT * FROM readings WHERE {' AND '.join(where)}
                ORDER BY recorded_at DESC LIMIT %s OFFSET %s""",
            params + [page["limit"], page["offset"]],
        )
        rows = cur.fetchall()
    return {
        "items": serialize_readings(conn, rows),
        "count": len(rows),
        "limit": page["limit"],
        "offset": page["offset"],
        "order": "recorded_at DESC",
    }


@router.get("/patients/{patient_id}/readings/latest")
def latest_reading(
    patient_id: str,
    user: dict = Depends(require_roles("admin", "physio", "patient")),
    conn: Connection = Depends(get_conn),
):
    patient = get_patient_for_user(conn, patient_id, user)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM readings WHERE patient_id = %s ORDER BY recorded_at DESC LIMIT 1",
            (patient["id"],),
        )
        row = cur.fetchone()
    if row is None:
        return {"reading": None}
    completion = load_completions(conn, [row["id"]]).get(str(row["id"]))
    return {"reading": serialize_reading(row, completion)}


@router.post("/patients/{patient_id}/readings", status_code=201)
def create_manual_reading(
    patient_id: str,
    payload: ManualReadingIn,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio")),
    conn: Connection = Depends(get_conn),
):
    patient = get_patient_or_404(conn, patient_id)
    recorded_at = payload.recorded_at or datetime.now(timezone.utc)
    values = {
        "heart_rate": payload.heart_rate,
        "spo2": payload.spo2,
        "systolic_bp": payload.systolic_bp,
        "diastolic_bp": payload.diastolic_bp,
        "temperature_c": payload.temperature_c,
        "sensor_accuracy_pct": payload.sensor_accuracy_pct,
        "fall_detected": payload.fall_detected,
        "is_synthetic": payload.is_synthetic,
    }
    flags = build_quality_flags(values, source="manual")
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO readings
                 (patient_id, device_id, source, recorded_at, heart_rate, spo2, systolic_bp,
                  diastolic_bp, temperature_c, temperature_source, sensor_accuracy_pct,
                  fall_detected, finger_detected, quality_flags, is_synthetic, created_by)
               VALUES (%s, NULL, 'manual', %s, %s, %s, %s, %s, %s, %s, %s, %s, NULL, %s, %s, %s)
               RETURNING *""",
            (
                patient["id"],
                recorded_at,
                payload.heart_rate,
                payload.spo2,
                payload.systolic_bp,
                payload.diastolic_bp,
                payload.temperature_c,
                payload.temperature_source,
                payload.sensor_accuracy_pct,
                payload.fall_detected,
                flags,
                payload.is_synthetic,
                user["id"],
            ),
        )
        row = cur.fetchone()
    audit(
        conn,
        action="reading.created",
        actor_user_id=str(user["id"]),
        entity_type="reading",
        entity_id=str(row["id"]),
        metadata={"patient_id": str(patient["id"]), "source": "manual", "is_synthetic": payload.is_synthetic},
        ip=client_ip(request),
    )
    return serialize_reading(row)


@router.post("/readings/{reading_id}/completion", status_code=201)
def complete_reading(
    reading_id: str,
    payload: ReadingCompletionIn,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio")),
    conn: Connection = Depends(get_conn),
):
    """Add a cuff reading and a thermometer reading to a device reading.

    The reading itself is not modified: the completion is stored beside it, and the
    agent runs on the completed values so the served model has all of its inputs.
    """
    reading = reading_for_user(conn, reading_id, user)
    completion = record_completion(conn, reading=reading, payload=payload, user=user, ip=client_ip(request))
    agent_run = run_agent(
        conn,
        patient_id=str(reading["patient_id"]),
        trigger="reading_completed",
        user=user,
        ip=client_ip(request),
    )
    return {
        "reading": serialize_reading(reading, completion),
        "agent_run": agent_run,
    }


@router.get("/readings/{reading_id}")
def read_reading(
    reading_id: str,
    user: dict = Depends(require_roles("admin", "physio", "patient")),
    conn: Connection = Depends(get_conn),
):
    reading = reading_for_user(conn, reading_id, user)
    completion = load_completions(conn, [reading["id"]]).get(str(reading["id"]))
    return serialize_reading(reading, completion)


@router.post("/readings/{reading_id}/predict")
def predict(
    reading_id: str,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio")),
    conn: Connection = Depends(get_conn),
):
    """Triage flags for a stored reading, plus the stored model's output.

    When a measurement is missing this says which ones; it never imputes a value to
    make the model run. A served prediction is stored in `predictions` with
    `is_clinical_claim = false`.
    """
    reading = reading_for_user(conn, reading_id, user)
    completion = load_completions(conn, [reading["id"]]).get(str(reading["id"]))
    reading = merge_completion(reading, completion)
    triage = compute_triage(reading)
    model = model_status(reading)

    prediction_id = None
    if model["available"]:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO predictions
                       (reading_id, model_name, model_version, model_label, model_confidence,
                        probabilities, triage_flags, is_clinical_claim, created_by)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, false, %s)
                   RETURNING id""",
                (
                    reading["id"],
                    model["name"],
                    model["version"],
                    model["label"],
                    model["confidence"],
                    Jsonb(model["probabilities"]),
                    Jsonb(triage["flags"]),
                    user["id"],
                ),
            )
            prediction_id = str(cur.fetchone()["id"])

    audit(
        conn,
        action="prediction.requested",
        actor_user_id=str(user["id"]),
        entity_type="reading",
        entity_id=reading_id,
        metadata={
            "model_available": model["available"],
            "reason": model["reason"],
            "prediction_id": prediction_id,
            "label": model.get("label"),
        },
        ip=client_ip(request),
    )
    return {
        "reading_id": str(reading["id"]),
        "triage": triage,
        "model": model,
        "prediction_id": prediction_id,
    }


@router.post("/predict")
def predict_from_values(
    payload: ManualReadingIn,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio")),
    conn: Connection = Depends(get_conn),
):
    """Run triage and the stored model on values typed into a form.

    Nothing is stored: the Manual Predictor screen is a sandbox, so it gets the
    model's answer without creating a reading for any patient. The response is
    the same `triage` + `model` pair `/readings/{id}/predict` returns.
    """
    values = payload.model_dump()
    triage = compute_triage(values)
    model = model_status(values)
    audit(
        conn,
        action="prediction.requested",
        actor_user_id=str(user["id"]),
        entity_type="prediction",
        entity_id=None,
        metadata={
            "source": "stateless_form",
            "model_available": model["available"],
            "reason": model["reason"],
            "label": model.get("label"),
        },
        ip=client_ip(request),
    )
    return {"triage": triage, "model": model}


@router.get("/readings/{reading_id}/predictions")
def list_predictions(
    reading_id: str,
    user: dict = Depends(require_roles("admin", "physio", "patient")),
    conn: Connection = Depends(get_conn),
):
    reading = reading_for_user(conn, reading_id, user)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM predictions WHERE reading_id = %s ORDER BY created_at DESC",
            (reading["id"],),
        )
        rows = cur.fetchall()
    return {
        "items": [
            {
                "id": str(row["id"]),
                "reading_id": str(row["reading_id"]),
                "model_name": row["model_name"],
                "model_version": row["model_version"],
                "model_label": row["model_label"],
                "model_confidence": float(row["model_confidence"]),
                "is_clinical_claim": row["is_clinical_claim"],
                "created_at": row["created_at"],
            }
            for row in rows
        ],
        "count": len(rows),
        "note": "No model output is produced in this milestone; this list is expected to be empty.",
    }
