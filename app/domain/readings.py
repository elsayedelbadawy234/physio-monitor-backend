"""Turning a readings row into JSON, and deciding what to record as absent."""
from typing import Any, Optional

from app.constants import QUALITY
from app.domain.triage import compute_triage, not_measured, not_measured_notes

NUMERIC_FIELDS = (
    "heart_rate",
    "spo2",
    "systolic_bp",
    "diastolic_bp",
    "temperature_c",
    "sensor_accuracy_pct",
)


def build_quality_flags(values: dict[str, Any], source: str) -> list[str]:
    flags: set[str] = set()
    missing = not_measured(values)
    if "blood_pressure" in missing:
        flags.add(QUALITY["blood_pressure_not_measured"])
    if "temperature" in missing:
        flags.add(QUALITY["temperature_not_measured"])
    if values.get("sensor_accuracy_pct") is None:
        flags.add(QUALITY["sensor_accuracy_missing"])
    if values.get("finger_detected") is False:
        flags.add(QUALITY["finger_not_detected"])
    if values.get("fall_detected") is True:
        flags.add(QUALITY["fall_reported"])
    if values.get("is_synthetic") is True:
        flags.add(QUALITY["synthetic_data"])
    if source == "manual":
        flags.add(QUALITY["manual_entry"])
    return sorted(flags)


def serialize_reading(row: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    reading = {
        "id": str(row["id"]),
        "patient_id": str(row["patient_id"]),
        "device_id": str(row["device_id"]) if row.get("device_id") else None,
        "source": row["source"],
        "client_ref": row.get("client_ref"),
        "recorded_at": row["recorded_at"],
        "received_at": row["received_at"],
        "heart_rate": num(row.get("heart_rate")),
        "spo2": num(row.get("spo2")),
        "systolic_bp": num(row.get("systolic_bp")),
        "diastolic_bp": num(row.get("diastolic_bp")),
        "temperature_c": num(row.get("temperature_c")),
        "temperature_source": row.get("temperature_source"),
        "sensor_accuracy_pct": num(row.get("sensor_accuracy_pct")),
        "fall_detected": row.get("fall_detected"),
        "finger_detected": row.get("finger_detected"),
        "quality_flags": list(row.get("quality_flags") or []),
        "is_synthetic": row.get("is_synthetic"),
    }
    triage = compute_triage(reading)
    reading["triage"] = triage
    reading["not_measured_notes"] = not_measured_notes(triage["not_measured"])
    return reading


def num(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
