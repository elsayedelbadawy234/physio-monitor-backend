"""Strings that travel with the data. Keep them next to the data they describe."""

MODEL_DISCLAIMER = (
    "Demo model trained on a synthetic dataset. Output is not a diagnosis and must not be "
    "used for clinical decisions."
)

TRIAGE_BASIS = (
    "Threshold rules applied to the values that were actually measured. Not a diagnosis."
)

QUALITY = {
    "blood_pressure_not_measured": "blood_pressure_not_measured",
    "temperature_not_measured": "temperature_not_measured",
    "sensor_accuracy_missing": "sensor_accuracy_missing",
    "finger_not_detected": "finger_not_detected",
    "fall_reported": "fall_reported",
    "synthetic_data": "synthetic_data",
    "manual_entry": "manual_entry",
}

REPORT_DISCLAIMER = (
    "This report lists measured values and threshold flags only. It contains no diagnostic "
    "model output and is not a medical diagnosis."
)
