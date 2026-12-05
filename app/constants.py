"""Strings that travel with the data. Keep them next to the data they describe."""

MODEL_DISCLAIMER = (
    "Demo model trained on a synthetic dataset. Output is not a diagnosis and must not be "
    "used for clinical decisions."
)

MODEL_NAME = "physio-random-forest"
MODEL_VERSION = "1.0.0"

MODEL_METHOD = (
    "RandomForestClassifier, 50 trees, max_depth 10, trained in the AI repository on the "
    "synthetic 60,000-row dataset. The four alert flags are rebuilt from the measured values "
    "in the encoding train.py used (NORMAL=1, ABNORMAL=0)."
)

MODEL_LABEL_MEANING = (
    "The label the stored model assigns, in the vocabulary of the synthetic dataset it was "
    "trained on. That dataset's labels were generated from the same five vital signs, so this "
    "is a match to the training data, not a finding about the patient."
)

TRIAGE_BASIS = (
    "Threshold rules applied to the values that were actually measured. Not a diagnosis."
)

QUALITY = {
    "blood_pressure_not_measured": "blood_pressure_not_measured",
    "temperature_not_measured": "temperature_not_measured",
    "sensor_accuracy_missing": "sensor_accuracy_missing",
    "sensor_accuracy_assumed": "sensor_accuracy_assumed",
    "finger_not_detected": "finger_not_detected",
    "fall_reported": "fall_reported",
    "synthetic_data": "synthetic_data",
    "manual_entry": "manual_entry",
}

REPORT_DISCLAIMER = (
    "This report lists measured values and threshold flags only. It contains no diagnostic "
    "model output and is not a medical diagnosis."
)
