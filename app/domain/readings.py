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

# Values a clinician may add to a device reading after the fact.
COMPLETION_FIELDS = ("systolic_bp", "diastolic_bp", "temperature_c", "temperature_source")

# The flags that a completion makes untrue: the value is present now, it was just
# not the device that measured it.
FLAGS_CLEARED_BY_COMPLETION = (
    QUALITY["blood_pressure_not_measured"],
    QUALITY["temperature_not_measured"],
)
FLAG_COMPLETED = "values_completed_by_hand"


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


def completion_json(completion: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if completion is None:
        return None
    return {
        "systolic_bp": num(completion.get("systolic_bp")),
        "diastolic_bp": num(completion.get("diastolic_bp")),
        "temperature_c": num(completion.get("temperature_c")),
        "temperature_source": completion.get("temperature_source"),
        "notes": completion.get("notes"),
        "entered_at": completion.get("created_at"),
    }


def merge_completion(reading: dict[str, Any], completion: Optional[dict[str, Any]]) -> dict[str, Any]:
    """The reading with a clinician's completion filled in.

    A measured value is never overwritten: a completion only fills fields the
    reading left empty.
    """
    merged = dict(reading)
    if not completion:
        return merged
    for field in COMPLETION_FIELDS:
        if merged.get(field) is None and completion.get(field) is not None:
            merged[field] = completion[field]
    return merged


def completed_fields(reading: dict[str, Any], completion: Optional[dict[str, Any]]) -> list[str]:
    if not completion:
        return []
    return [
        field
        for field in ("systolic_bp", "diastolic_bp", "temperature_c")
        if reading.get(field) is None and completion.get(field) is not None
    ]


def serialize_reading(
    row: Optional[dict[str, Any]], completion: Optional[dict[str, Any]] = None
) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    stored_flags = list(row.get("quality_flags") or [])
    added = completed_fields(row, completion)
    flags = [flag for flag in stored_flags if flag not in FLAGS_CLEARED_BY_COMPLETION] if added else stored_flags
    if added and FLAG_COMPLETED not in flags:
        flags = sorted([*flags, FLAG_COMPLETED])

    merged = merge_completion(
        {
            "systolic_bp": row.get("systolic_bp"),
            "diastolic_bp": row.get("diastolic_bp"),
            "temperature_c": row.get("temperature_c"),
            "temperature_source": row.get("temperature_source"),
        },
        completion,
    )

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
        "systolic_bp": num(merged.get("systolic_bp")),
        "diastolic_bp": num(merged.get("diastolic_bp")),
        "temperature_c": num(merged.get("temperature_c")),
        "temperature_source": merged.get("temperature_source"),
        "sensor_accuracy_pct": num(row.get("sensor_accuracy_pct")),
        "fall_detected": row.get("fall_detected"),
        "finger_detected": row.get("finger_detected"),
        "quality_flags": flags,
        "is_synthetic": row.get("is_synthetic"),
        "completion": completion_json(completion),
        "values_completed_by_hand": added,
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
