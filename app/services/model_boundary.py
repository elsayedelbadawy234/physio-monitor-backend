"""The seam where the trained Random Forest is served.

The model is the stored artefact from the AI repository: `physio_monitor_rf_optimized.pkl`
(50 trees, max_depth 10) with the scaler and target encoder that were fitted beside
it. Nothing about it is retrained or replaced here.

The feature contract is recorded because it is easy to get wrong and silent when it
is wrong:

  features = [heart_rate, spo2, systolic_bp, diastolic_bp, temperature_c,
              fall_detected, sensor_accuracy_pct,
              heart_rate_alert, spo2_alert, blood_pressure_alert, temperature_alert]

`train.py` re-fitted one LabelEncoder per alert column, and LabelEncoder sorts
alphabetically, so in the stored model NORMAL maps to 1 and ABNORMAL maps to 0
(confirmed against scaler.mean_: the heart-rate-alert mean is 0.62, matching the
61.7% NORMAL in the CSV). The old Streamlit app built those four flags as
`normal = 0`, which is the inversion that returned "Diabetes Mellitus 50.7%" for a
normal 76 bpm / 98% reading. The constants below name the encoding and the ranges
that produce it; `tests/test_api.py` fails if a normal reading stops coming back
Healthy.

Nothing here is a diagnosis: the model was trained on a synthetic dataset whose
labels were generated from these same vital signs, so its output is a labelled
match to that data, not a clinical finding. `is_clinical_claim` is stored false.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from app.constants import (
    MODEL_DISCLAIMER,
    MODEL_LABEL_MEANING,
    MODEL_METHOD,
    MODEL_NAME,
    MODEL_VERSION,
    QUALITY,
)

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

# The encoding the stored model was trained with. Writing these the intuitive way
# round (normal=0) is the bug this module exists to prevent.
ALERT_ABNORMAL = 0
ALERT_NORMAL = 1
FALL_NO = 0
FALL_YES = 1

# The ranges the training CSV used to build its alert columns. Each rule reproduces
# its column on 100% of the 60,000 rows.
HR_NORMAL = (60.0, 100.0)
SPO2_NORMAL_MIN = 95.0
BP_NORMAL_MAX = (140.0, 90.0)
TEMP_NORMAL_MAX = 37.5

# The ESP32 + MAX30102 does not report a sensor-accuracy figure, but the model was
# trained with one. Refusing every device reading would leave the AI panel empty on
# exactly the readings the device produces, so the one missing feature is filled
# with the median of the training data's Data Accuracy column (93.0; the column
# spans 85-100, mean 92.51) and every response says so in `assumptions`.
SENSOR_ACCURACY_ASSUMED = 93.0
SENSOR_ACCURACY_ASSUMED_REASON = (
    "The device does not report sensor accuracy. 93.0 is the median of the training "
    "data's Data Accuracy column (range 85-100, mean 92.51)."
)

DATA_DIR = Path(__file__).resolve().parent / "data"
MODEL_FILE = DATA_DIR / "physio_monitor_rf_optimized.pkl"
SCALER_FILE = DATA_DIR / "feature_scaler.pkl"
TARGET_FILE = DATA_DIR / "le_target.pkl"
METRICS_FILE = DATA_DIR / "model_metrics.json"

_loaded: Optional[dict[str, Any]] = None
_failure: Optional[str] = None


def required_features() -> tuple[str, ...]:
    """The measurements a reading has to carry. Everything else is computed or assumed."""
    return ("heart_rate", "spo2", "systolic_bp", "diastolic_bp", "temperature_c")


def assumptions(reading: dict[str, Any]) -> list[dict[str, Any]]:
    """Inputs that were filled rather than measured. Empty when nothing was filled."""
    if _number(reading.get("sensor_accuracy_pct")) is not None:
        return []
    return [
        {
            "field": "sensor_accuracy_pct",
            "value": SENSOR_ACCURACY_ASSUMED,
            "reason": SENSOR_ACCURACY_ASSUMED_REASON,
            "flag": QUALITY["sensor_accuracy_assumed"],
        }
    ]


def sensor_accuracy(reading: dict[str, Any]) -> float:
    value = _number(reading.get("sensor_accuracy_pct"))
    return SENSOR_ACCURACY_ASSUMED if value is None else value


def missing_features(reading: dict[str, Any]) -> list[str]:
    return [field for field in required_features() if _number(reading.get(field)) is None]


def alert_flags(reading: dict[str, Any]) -> list[int]:
    """The four alert columns, built the way the training data built them."""
    heart_rate = _number(reading["heart_rate"])
    spo2 = _number(reading["spo2"])
    systolic = _number(reading["systolic_bp"])
    diastolic = _number(reading["diastolic_bp"])
    temperature = _number(reading["temperature_c"])
    return [
        ALERT_NORMAL if HR_NORMAL[0] <= heart_rate <= HR_NORMAL[1] else ALERT_ABNORMAL,
        ALERT_NORMAL if spo2 >= SPO2_NORMAL_MIN else ALERT_ABNORMAL,
        ALERT_NORMAL if (systolic <= BP_NORMAL_MAX[0] and diastolic <= BP_NORMAL_MAX[1]) else ALERT_ABNORMAL,
        ALERT_NORMAL if temperature <= TEMP_NORMAL_MAX else ALERT_ABNORMAL,
    ]


def build_features(reading: dict[str, Any]) -> list[float]:
    fall = FALL_YES if reading.get("fall_detected") is True else FALL_NO
    return [
        _number(reading["heart_rate"]),
        _number(reading["spo2"]),
        _number(reading["systolic_bp"]),
        _number(reading["diastolic_bp"]),
        _number(reading["temperature_c"]),
        float(fall),
        sensor_accuracy(reading),
        *[float(flag) for flag in alert_flags(reading)],
    ]


def _load() -> Optional[dict[str, Any]]:
    global _loaded, _failure
    if _loaded is not None:
        return _loaded
    if _failure is not None:
        return None
    try:
        import joblib  # imported here so the API still boots if the model stack is absent

        _loaded = {
            "model": joblib.load(MODEL_FILE),
            "scaler": joblib.load(SCALER_FILE),
            "target": joblib.load(TARGET_FILE),
        }
        return _loaded
    except Exception as error:  # a missing artefact must not take telemetry down
        _failure = f"{type(error).__name__}: {error}"
        return None


def status() -> dict[str, Any]:
    loaded = _load()
    if loaded is None:
        return {"name": MODEL_NAME, "version": MODEL_VERSION, "loaded": False, "reason": _failure}
    return {
        "name": MODEL_NAME,
        "version": MODEL_VERSION,
        "loaded": True,
        "classes": [str(name) for name in loaded["target"].classes_],
        "trees": len(getattr(loaded["model"], "estimators_", [])),
    }


def measured() -> dict[str, Any]:
    """Numbers measured once, stored beside the artefact, never recomputed at runtime."""
    try:
        return json.loads(METRICS_FILE.read_text())
    except Exception:
        return {}


def model_status(reading: dict[str, Any]) -> dict[str, Any]:
    """Everything `/predict` reports under `model`."""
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
            "assumptions": assumptions(reading),
            "disclaimer": MODEL_DISCLAIMER,
        }

    loaded = _load()
    if loaded is None:
        return {
            "available": False,
            "reason": "model_artifact_unavailable",
            "missing_features": [],
            "message": (
                "All model inputs are present, but the stored model did not load, so no "
                "prediction is produced. This is a deployment problem, not a data problem."
            ),
            "detail": _failure,
            "assumptions": assumptions(reading),
            "disclaimer": MODEL_DISCLAIMER,
        }

    import numpy as np

    features = np.array([build_features(reading)], dtype=float)
    scaled = loaded["scaler"].transform(features)
    probabilities = loaded["model"].predict_proba(scaled)[0]
    best = int(np.argmax(probabilities))
    classes = [str(name) for name in loaded["target"].classes_]

    return {
        "available": True,
        "reason": "served_model_output",
        "missing_features": [],
        "name": MODEL_NAME,
        "version": MODEL_VERSION,
        "method": MODEL_METHOD,
        "label": classes[best],
        "confidence": round(float(probabilities[best]), 4),
        "probabilities": {name: round(float(probabilities[i]), 4) for i, name in enumerate(classes)},
        "label_meaning": MODEL_LABEL_MEANING,
        "assumptions": assumptions(reading),
        "measured": measured(),
        "not_a_diagnosis": True,
        "disclaimer": MODEL_DISCLAIMER,
    }


def _number(value: Optional[Any]) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
