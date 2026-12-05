"""Threshold rules over measured values only.

Deliberately not a diagnosis and deliberately not a confidence score: the old
Streamlit app wrapped these rules in invented "91-98%" numbers. Here we report the
flag and the value that triggered it, and nothing else.
"""
from typing import Any, Optional

from app.constants import TRIAGE_BASIS

MESSAGES = {
    "blood_pressure": (
        "Blood pressure is not measured by the ESP32 + MAX30102 hardware. Values are only "
        "stored when a clinician enters a cuff reading."
    ),
    "temperature": (
        "Body temperature is not measured by this hardware. The original firmware printed a "
        "hardcoded 36.8; the API only accepts a temperature with an explicit source "
        "(external thermometer)."
    ),
    "ecg": "There is no ECG sensor. Any ECG waveform shown by the app is generated for display, not measured.",
}


def compute_triage(reading: dict[str, Any]) -> dict[str, Any]:
    flags: list[dict[str, Any]] = []
    hr = _num(reading.get("heart_rate"))
    spo2 = _num(reading.get("spo2"))
    sys_bp = _num(reading.get("systolic_bp"))
    dia_bp = _num(reading.get("diastolic_bp"))
    temp = _num(reading.get("temperature_c"))

    if reading.get("fall_detected") is True:
        flags.append(
            {
                "code": "fall_reported",
                "severity": "critical",
                "message": "Device reported a fall. Treat as an emergency check, not as a diagnosis.",
            }
        )

    if spo2 is not None:
        if spo2 < 92:
            flags.append(
                {
                    "code": "hypoxia",
                    "severity": "critical",
                    "value": spo2,
                    "unit": "%",
                    "message": "SpO2 below 92% (device-reported, uncalibrated).",
                }
            )
        elif spo2 < 95:
            flags.append(
                {
                    "code": "low_spo2",
                    "severity": "warn",
                    "value": spo2,
                    "unit": "%",
                    "message": "SpO2 below 95% (device-reported, uncalibrated).",
                }
            )

    if hr is not None:
        if hr > 110:
            flags.append(
                {"code": "tachycardia", "severity": "warn", "value": hr, "unit": "bpm", "message": "Heart rate above 110 bpm."}
            )
        elif hr < 50:
            flags.append(
                {"code": "bradycardia", "severity": "warn", "value": hr, "unit": "bpm", "message": "Heart rate below 50 bpm."}
            )

    if sys_bp is not None and dia_bp is not None and (sys_bp >= 140 or dia_bp >= 90):
        flags.append(
            {
                "code": "high_blood_pressure",
                "severity": "warn",
                "value": {"systolic": sys_bp, "diastolic": dia_bp},
                "unit": "mmHg",
                "message": "Cuff reading at or above 140/90 mmHg.",
            }
        )

    if temp is not None and temp >= 38:
        flags.append(
            {"code": "fever", "severity": "warn", "value": temp, "unit": "C", "message": "Temperature at or above 38 C."}
        )

    return {"flags": flags, "not_measured": not_measured(reading), "basis": TRIAGE_BASIS}


def not_measured(reading: dict[str, Any]) -> list[str]:
    missing = []
    if reading.get("systolic_bp") is None or reading.get("diastolic_bp") is None:
        missing.append("blood_pressure")
    if reading.get("temperature_c") is None:
        missing.append("temperature")
    return missing


def not_measured_notes(missing: list[str]) -> list[dict[str, str]]:
    return [{"field": key, "note": MESSAGES[key]} for key in missing if key in MESSAGES]


def _num(value: Optional[Any]) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
