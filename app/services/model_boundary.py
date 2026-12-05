"""The seam where the trained Random Forest will be served.

Milestone 1 does not serve model output: nothing in the API, the reports or the UI
may present a prediction as a diagnosis, and the model was trained on a synthetic
dataset (a normal reading comes back as "Diabetes Mellitus" at ~50% confidence).
So `/predict` reports what is missing and returns no label.

The feature contract is recorded here because it is easy to get wrong and silent
when it is wrong:

  features = [heart_rate, spo2, systolic_bp, diastolic_bp, temperature_c,
              fall_detected, sensor_accuracy_pct,
              heart_rate_alert, spo2_alert, blood_pressure_alert, temperature_alert]

`train.py` re-fitted one LabelEncoder across the alert columns, so in the stored
model NORMAL maps to 1 and ABNORMAL maps to 0 (confirmed against scaler.mean_:
the heart-rate-alert mean is 0.62, matching the 61.7% NORMAL in the CSV). Encoding
it the intuitive way round changes every prediction.

When the model is served it goes here: load the three pickles, build the vector in
this order, return label + predict_proba, and never fill a missing feature with a
default.
"""
from typing import Any

from app.constants import MODEL_DISCLAIMER

FEATURE_ORDER = [
    "heart_rate",
    "spo2",
    "systolic_bp",
    "diastolic_bp",
    "temperature_c",
    "fall_detected",
    "sensor_accuracy_pct",
    "heart_rate_alert",
    "spo2_alert",
    "blood_pressure_alert",
    "temperature_alert",
]


def missing_features(reading: dict[str, Any]) -> list[str]:
    required = ("heart_rate", "spo2", "systolic_bp", "diastolic_bp", "temperature_c")
    return [field for field in required if reading.get(field) is None]


def model_status(reading: dict[str, Any]) -> dict[str, Any]:
    missing = missing_features(reading)
    if missing:
        return {
            "available": False,
            "reason": "incomplete_measurements",
            "missing_features": missing,
            "message": (
                "The model needs heart rate, SpO2, blood pressure and temperature. Missing "
                "values are not filled with defaults, so no prediction is produced."
            ),
            "disclaimer": MODEL_DISCLAIMER,
        }
    return {
        "available": False,
        "reason": "not_served_in_v1",
        "missing_features": [],
        "message": (
            "All model inputs are present, but this milestone does not serve the Random "
            "Forest: it is trained on synthetic data and must not be shown as a diagnosis. "
            "The triage flags are threshold rules, not model output."
        ),
        "disclaimer": MODEL_DISCLAIMER,
    }
