"""Building and storing the JSON report snapshot.

A report is computed once and stored as jsonb, so it keeps saying what was true
when it was generated: which fields were measured, which were not, and what the
threshold rules flagged. No model output is included.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from app.constants import MODEL_DISCLAIMER, REPORT_DISCLAIMER, TRIAGE_BASIS
from app.deps import session_json
from app.domain.readings import merge_completion, num, serialize_reading
from app.domain.triage import compute_triage, not_measured
from app.services.model_boundary import model_status
from app.services.reading_completions import load_for as load_completions
from app.errors import not_found
from app.services.access import get_patient_or_404
from app.services.audit import audit


def build_report_summary(
    conn: Connection,
    *,
    patient: dict[str, Any],
    session: Optional[dict[str, Any]],
    period_start: datetime,
    period_end: datetime,
    notes: Optional[str] = None,
    basis: str = "explicit_period",
    include_model_output: bool = False,
) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """SELECT * FROM readings
               WHERE patient_id = %s AND recorded_at >= %s AND recorded_at <= %s
               ORDER BY recorded_at ASC""",
            (patient["id"], period_start, period_end),
        )
        readings = cur.fetchall()
        cur.execute(
            """SELECT * FROM sessions
               WHERE patient_id = %s AND started_at >= %s AND started_at <= %s
               ORDER BY started_at ASC""",
            (patient["id"], period_start, period_end),
        )
        sessions = cur.fetchall()

    completions = load_completions(conn, [row["id"] for row in readings])
    flag_counts: dict[str, int] = {}
    measured = {"heart_rate": 0, "spo2": 0, "blood_pressure": 0, "temperature": 0}
    stats: dict[str, dict[str, float]] = {}

    for reading in readings:
        completed = merge_completion(reading, completions.get(str(reading["id"])))
        values = {
            "heart_rate": num(completed.get("heart_rate")),
            "spo2": num(completed.get("spo2")),
            "systolic_bp": num(completed.get("systolic_bp")),
            "diastolic_bp": num(completed.get("diastolic_bp")),
            "temperature_c": num(completed.get("temperature_c")),
            "fall_detected": completed.get("fall_detected"),
        }
        for flag in compute_triage(values)["flags"]:
            flag_counts[flag["code"]] = flag_counts.get(flag["code"], 0) + 1
        for key in ("heart_rate", "spo2"):
            if values[key] is not None:
                measured[key] += 1
                _accumulate(stats, key, values[key])
        if values["temperature_c"] is not None:
            measured["temperature"] += 1
            _accumulate(stats, "temperature_c", values["temperature_c"])
        if values["systolic_bp"] is not None and values["diastolic_bp"] is not None:
            measured["blood_pressure"] += 1
            _accumulate(stats, "systolic_bp", values["systolic_bp"])
            _accumulate(stats, "diastolic_bp", values["diastolic_bp"])

    total = len(readings)
    coverage = {
        key: (round(count / total, 3) if total else 0.0) for key, count in measured.items()
    }
    absent = not_measured(
        {
            "systolic_bp": None if measured["blood_pressure"] == 0 else 0,
            "diastolic_bp": None if measured["blood_pressure"] == 0 else 0,
            "temperature_c": None if measured["temperature"] == 0 else 0,
        }
    )

    return {
        "report_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "patient": {
            "id": str(patient["id"]),
            "full_name": patient["full_name"],
            "date_of_birth": patient["date_of_birth"].isoformat() if patient["date_of_birth"] else None,
            "sex": patient["sex"],
            "primary_condition": patient["primary_condition"],
        },
        "period": {"start": period_start.isoformat(), "end": period_end.isoformat(), "basis": basis},
        "session": session_json(session) if session else None,
        "readings": {
            "count": total,
            "first_recorded_at": readings[0]["recorded_at"] if total else None,
            "last_recorded_at": readings[-1]["recorded_at"] if total else None,
            "measurement_coverage": coverage,
            "summary_stats": stats,
            "series": [
                serialize_reading(reading, completions.get(str(reading["id"])))
                for reading in readings
            ],
        },
        "sessions": [session_json(row) for row in sessions],
        "triage_summary": {"flag_counts": flag_counts, "basis": TRIAGE_BASIS},
        "data_integrity": {
            "not_measured": absent,
            "notes": [
                "Blood pressure and temperature are only present when a clinician entered them from a cuff or thermometer.",
                "Device readings are raw, uncalibrated photoplethysmography values from a MAX30102 sensor.",
                "No ECG signal exists in this system; any waveform shown in a UI is generated for display.",
            ],
            "synthetic_data_present": any(row.get("is_synthetic") for row in readings),
        },
        "clinician_notes": notes,
        "model_output_included": include_model_output,
        "model_appendix": _model_appendix(readings, completions) if include_model_output else None,
        "disclaimer": REPORT_DISCLAIMER,
    }


def _model_appendix(
    readings: list[dict[str, Any]], completions: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """The served model's output per reading, only when the report asks for it.

    It is an appendix on purpose: the report body stays a record of what was
    measured. Every entry carries the model's own disclaimer, and a reading the
    model cannot score is listed as not scored rather than filled in.
    """
    items = []
    for reading in readings:
        merged = merge_completion(reading, completions.get(str(reading["id"])))
        status = model_status(merged)
        items.append(
            {
                "reading_id": str(reading["id"]),
                "recorded_at": reading["recorded_at"],
                "scored": bool(status.get("available")),
                "label": status.get("label"),
                "confidence": status.get("confidence"),
                "reason": status.get("reason"),
                "missing_features": status.get("missing_features") or [],
            }
        )
    scored = sum(1 for item in items if item["scored"])
    return {
        "included": True,
        "scored_readings": scored,
        "readings": len(items),
        "note": MODEL_DISCLAIMER,
        "label_meaning": (
            "The label is what the stored model assigns in the vocabulary of the synthetic "
            "dataset it was trained on. Its labels were generated from the same vital signs, "
            "so this is a match to the training data, not a finding about the patient."
        ),
        "items": items,
    }


def create_report(
    conn: Connection,
    *,
    patient_id: str,
    session_id: Optional[str],
    period_start: Optional[datetime],
    period_end: Optional[datetime],
    notes: Optional[str],
    user: dict[str, Any],
    ip: Optional[str] = None,
    include_model_output: bool = False,
) -> dict[str, Any]:
    patient = get_patient_or_404(conn, patient_id)
    session = None
    if session_id:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM sessions WHERE id = %s AND patient_id = %s", (session_id, patient_id)
            )
            session = cur.fetchone()
        if session is None:
            raise not_found("Session not found for this patient")

    basis = "explicit_period"
    if period_start:
        start = period_start
    elif session:
        # A session report covers the session plus the hour before it, so the
        # readings that led into the session are part of the record.
        start = session["started_at"] - timedelta(minutes=60)
        basis = "session_window_plus_60m_baseline"
    else:
        start = datetime.now(timezone.utc) - timedelta(hours=24)
        basis = "last_24h"
    end = period_end or (session["ended_at"] if session else None) or datetime.now(timezone.utc)
    start, end = _as_utc(start), _as_utc(end)
    if end < start:
        raise not_found("period_end is before period_start")

    summary = build_report_summary(
        conn,
        patient=patient,
        session=session,
        period_start=start,
        period_end=end,
        notes=notes,
        basis=basis,
        include_model_output=include_model_output,
    )
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO reports (patient_id, session_id, generated_by, period_start, period_end, summary)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING *""",
            (patient_id, session_id, user["id"], start, end, Jsonb(jsonable(summary))),
        )
        row = cur.fetchone()
    audit(
        conn,
        action="report.created",
        actor_user_id=str(user["id"]),
        entity_type="report",
        entity_id=str(row["id"]),
        metadata={
            "patient_id": str(patient_id),
            "session_id": str(session_id) if session_id else None,
            "include_model_output": include_model_output,
        },
        ip=ip,
    )
    return row


def report_json(row: dict[str, Any], include_summary: bool = True) -> dict[str, Any]:
    payload = {
        "id": str(row["id"]),
        "patient_id": str(row["patient_id"]),
        "session_id": str(row["session_id"]) if row.get("session_id") else None,
        "generated_by": str(row["generated_by"]) if row.get("generated_by") else None,
        "generated_at": row["generated_at"],
        "period_start": row["period_start"],
        "period_end": row["period_end"],
        "format": row["format"],
    }
    if include_summary:
        payload["summary"] = row["summary"]
    return payload


def _accumulate(stats: dict[str, dict[str, float]], key: str, value: float) -> None:
    entry = stats.get(key)
    if entry is None:
        stats[key] = {"count": 1, "min": value, "max": value, "mean": round(value, 2)}
        return
    running_total = entry["mean"] * entry["count"] + value
    entry["count"] += 1
    entry["min"] = min(entry["min"], value)
    entry["max"] = max(entry["max"], value)
    entry["mean"] = round(running_total / entry["count"], 2)


def _as_utc(value: datetime) -> datetime:
    """Timestamps in the snapshot are UTC, so two reports never disagree on format."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def jsonable(value: Any) -> Any:
    """Make the snapshot safe for jsonb: dates to ISO strings, Decimal to float."""
    if isinstance(value, dict):
        return {key: jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, UUID):
        return str(value)
    return value
