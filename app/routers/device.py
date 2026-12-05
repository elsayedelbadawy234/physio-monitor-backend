"""Device ingestion. The only way data enters without a human.

The ESP32 measures heart rate and SpO2 and nothing else, so a payload with those
two values is complete. Retries are idempotent through client_ref, and a
temperature is refused unless it says where it came from.
"""
from collections import deque
from datetime import datetime, timezone
from time import monotonic
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, Request, Response
from psycopg import Connection
from psycopg.types.json import Jsonb

from app.config import config
from app.db import get_conn
from app.deps import client_ip
from app.domain.readings import build_quality_flags, serialize_reading
from app.domain.triage import compute_triage, not_measured
from app.errors import conflict, too_many_requests, unauthorized
from app.schemas import DeviceReadingIn
from app.security import device_key_matches
from app.services.audit import audit

router = APIRouter(prefix="/device", tags=["device"])

_recent_requests: dict[str, deque] = {}
KNOWN_FIELDS = set(DeviceReadingIn.model_fields)


def authenticate_device(conn: Connection, device_id: str, key: Optional[str]) -> dict[str, Any]:
    if not key:
        raise unauthorized("Send an X-Device-Key header")
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM devices WHERE device_id = %s AND is_active = true", (device_id,))
        device = cur.fetchone()
    if device is None or not device_key_matches(key, device["api_key_hash"]):
        raise unauthorized("Unknown device or wrong key")
    return device


def check_rate_limit(device_id: str) -> None:
    limit = config.device_rate_limit_per_minute
    now = monotonic()
    window = _recent_requests.setdefault(device_id, deque())
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= limit:
        raise too_many_requests(f"More than {limit} readings per minute from this device")
    window.append(now)


@router.post("/readings", status_code=201)
async def ingest_reading(
    request: Request,
    payload: DeviceReadingIn,
    response: Response,
    conn: Connection = Depends(get_conn),
):
    raw = await request.json()
    device = authenticate_device(conn, payload.device_id, request.headers.get("x-device-key"))
    check_rate_limit(payload.device_id)

    if device["patient_id"] is None:
        raise conflict("Device is not assigned to a patient yet")

    recorded_at = payload.recorded_at or datetime.now(timezone.utc)
    values = {
        "heart_rate": payload.heart_rate,
        "spo2": payload.spo2,
        "systolic_bp": None,
        "diastolic_bp": None,
        "temperature_c": payload.temperature_c,
        "sensor_accuracy_pct": payload.sensor_accuracy_pct,
        "fall_detected": payload.fall_detected,
        "finger_detected": payload.finger_detected,
        "is_synthetic": False,
    }
    flags = build_quality_flags(values, source="device")

    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO readings
                 (patient_id, device_id, source, client_ref, recorded_at, heart_rate, spo2,
                  systolic_bp, diastolic_bp, temperature_c, temperature_source,
                  sensor_accuracy_pct, fall_detected, finger_detected, quality_flags,
                  is_synthetic, raw_payload)
               VALUES (%s, %s, 'device', %s, %s, %s, %s, NULL, NULL, %s, %s, %s, %s, %s, %s, false, %s)
               ON CONFLICT (device_id, client_ref) WHERE client_ref IS NOT NULL DO NOTHING
               RETURNING *""",
            (
                device["patient_id"],
                device["id"],
                payload.client_ref,
                recorded_at,
                payload.heart_rate,
                payload.spo2,
                payload.temperature_c,
                payload.temperature_source,
                payload.sensor_accuracy_pct,
                payload.fall_detected,
                payload.finger_detected,
                flags,
                Jsonb(raw),
            ),
        )
        row = cur.fetchone()

        duplicate = False
        if row is None and payload.client_ref:
            duplicate = True
            response.status_code = 200
            cur.execute(
                "SELECT * FROM readings WHERE device_id = %s AND client_ref = %s",
                (device["id"], payload.client_ref),
            )
            row = cur.fetchone()

        cur.execute(
            """UPDATE devices
               SET last_seen_at = now(),
                   firmware_version = COALESCE(%s, firmware_version)
               WHERE id = %s""",
            (payload.firmware_version, device["id"]),
        )

    if not duplicate:
        audit(
            conn,
            action="reading.created",
            actor_type="device",
            actor_device_id=str(device["id"]),
            entity_type="reading",
            entity_id=str(row["id"]),
            metadata={"patient_id": str(device["patient_id"]), "source": "device"},
            ip=client_ip(request),
        )

    triage = compute_triage(row)
    return {
        "reading_id": str(row["id"]),
        "duplicate": duplicate,
        "accepted": {
            key: value
            for key, value in {
                "heart_rate": row["heart_rate"],
                "spo2": row["spo2"],
                "temperature_c": row["temperature_c"],
                "fall_detected": row["fall_detected"],
            }.items()
            if value is not None
        },
        "ignored": sorted(set(raw) - KNOWN_FIELDS),
        "not_measured": not_measured(row),
        "quality_flags": list(row["quality_flags"]),
        "triage": triage,
        "reading": serialize_reading(row),
    }


@router.get("/me")
def device_me(
    device_id: str = Query(..., max_length=100),
    request: Request = None,
    conn: Connection = Depends(get_conn),
):
    device = authenticate_device(conn, device_id, request.headers.get("x-device-key"))
    with conn.cursor() as cur:
        cur.execute(
            """SELECT d.device_id, d.label, d.firmware_version, d.last_seen_at, d.is_active,
                      p.id AS patient_id, p.full_name AS patient_name
               FROM devices d LEFT JOIN patients p ON p.id = d.patient_id
               WHERE d.id = %s""",
            (device["id"],),
        )
        row = cur.fetchone()
    return {
        "device_id": row["device_id"],
        "label": row["label"],
        "firmware_version": row["firmware_version"],
        "last_seen_at": row["last_seen_at"],
        "is_active": row["is_active"],
        "patient_id": str(row["patient_id"]) if row["patient_id"] else None,
        "patient_name": row["patient_name"],
    }
