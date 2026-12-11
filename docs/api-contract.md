# Physio Monitor AI — API contract (v1)

Status: implemented in v0.1.0 (FastAPI + PostgreSQL). This document is the contract
the code follows; the small deviations from the original design are listed at the
end under "Implementation notes".

Base URL: `/api/v1`. All bodies are JSON (`content-type: application/json`).
All timestamps are ISO 8601 with an offset (`2026-12-05T08:31:02Z`). Numbers are
JSON numbers, not strings. `null` means "not measured", never "normal".

## Conventions

**Auth.** `Authorization: Bearer <jwt>` for humans. The token carries `sub` (user
id), `role`, `email`, and expires in 12 hours. Devices use `X-Device-Key` instead
and can only reach `/device/*`.

**Errors.** Every non-2xx response is:

```json
{ "error": { "code": "forbidden", "message": "Requires role: admin or physio",
             "details": [ { "part": "body", "path": "systolic_bp", "message": "..." } ],
             "request_id": "8f3c..." } }
```

Codes: `bad_request` (400), `unauthorized` (401), `forbidden` (403), `not_found`
(404), `conflict` (409), `unprocessable` (422, validation), `service_unavailable`
(503, model service down), `internal_error` (500).

**Lists.** `{ "items": [...], "count": 20, "total": 143, "limit": 50, "offset": 0 }`.
Query params: `limit` (1–200, default 50), `offset`, `from`, `to` (ISO dates).

**Nothing in this API may claim a diagnosis.** Every response that carries model
output includes a `disclaimer` string, and every reading says what was not
measured. There is no ECG endpoint because there is no ECG sensor.

## Endpoints by flow

### 0. Auth and accounts

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| POST | `/auth/login` | public | email + password → token |
| GET | `/auth/me` | any | current user |
| POST | `/auth/change-password` | any | change own password |
| GET | `/users` | admin | list accounts |
| POST | `/users` | admin | create an account with a role |
| PATCH | `/users/:id` | admin | rename, change role, deactivate, reset password |

```http
POST /api/v1/auth/login
{ "email": "physio@example.com", "password": "..." }

200 { "token": "eyJ...", "expires_in": "12h",
      "user": { "id": "…", "email": "…", "full_name": "…", "role": "physio" } }
```

Role assignment is admin-only on purpose: a public signup that lets you pick
`physio` would hand out access to patient records.

### 1. Patients

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| GET | `/patients?q=&include_archived=` | admin, physio | list patients |
| POST | `/patients` | admin, physio | create |
| GET | `/patients/:id` | admin, physio, own patient | read |
| PATCH | `/patients/:id` | admin, physio | update |
| DELETE | `/patients/:id` | admin | archive (soft delete) |

```http
POST /api/v1/patients
{ "full_name": "Mona Adel", "date_of_birth": "1998-04-12", "sex": "female",
  "height_cm": 165, "weight_kg": 62, "primary_condition": "post-op knee rehab" }

201 { "id": "…", "full_name": "Mona Adel", "…": "…", "archived_at": null }
```

`GET /patients` returns only the caller's own record for a `patient` role.

### 2. Readings (the live monitoring flow)

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| GET | `/patients/:id/readings?from=&to=&limit=&offset=` | admin, physio, own patient | history, newest first |
| GET | `/patients/:id/readings/latest` | admin, physio, own patient | last reading or `{ "reading": null }` |
| GET | `/readings/:id` | admin, physio, own patient | one reading |
| POST | `/patients/:id/readings` | admin, physio | manual entry (cuff / thermometer) |
| POST | `/device/readings` | device key | device ingestion, see §5 |

A reading as the API returns it:

```json
{
  "id": "…",
  "patient_id": "…",
  "device_id": "…",
  "source": "device",
  "recorded_at": "2026-12-05T08:31:02Z",
  "received_at": "2026-12-05T08:31:03Z",
  "heart_rate": 78.5,
  "spo2": 97.0,
  "systolic_bp": null,
  "diastolic_bp": null,
  "temperature_c": null,
  "temperature_source": null,
  "sensor_accuracy_pct": null,
  "fall_detected": false,
  "finger_detected": true,
  "quality_flags": ["blood_pressure_not_measured", "temperature_not_measured", "sensor_accuracy_missing"],
  "is_synthetic": false,
  "triage": {
    "flags": [],
    "not_measured": ["blood_pressure", "temperature"],
    "basis": "Threshold rules applied to the values that were actually measured. Not a diagnosis."
  },
  "not_measured_notes": [
    { "field": "blood_pressure", "note": "Blood pressure is not measured by the ESP32 + MAX30102 hardware. …" },
    { "field": "temperature", "note": "Body temperature is not measured by this hardware. …" }
  ]
}
```

Manual entry (the only way blood pressure or temperature can appear):

```http
POST /api/v1/patients/:id/readings
{ "recorded_at": "2026-12-05T09:00:00Z",
  "heart_rate": 76, "spo2": 98,
  "systolic_bp": 128, "diastolic_bp": 82,
  "temperature_c": 37.1, "temperature_source": "external_thermometer",
  "sensor_accuracy_pct": 95,
  "is_synthetic": false }

201 { "id": "…", "source": "manual", "quality_flags": ["manual_entry"], "…": "…" }
```

Validation rules: at least one measurement; systolic and diastolic together;
`temperature_c` requires `temperature_source`; ranges HR 1–300, SpO2 50–100, BP
50–300 / 20–200, temperature 30–45. Out-of-range values are rejected, not clamped.

### 3. Prediction and triage (the AI flow)

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| POST | `/readings/:id/predict` | admin, physio | run triage + model on a stored reading |
| GET | `/readings/:id/predictions` | admin, physio, own patient | prediction history |

```http
POST /api/v1/readings/:id/predict

200 {
  "reading_id": "…",
  "triage": { "flags": [ { "code": "tachycardia", "severity": "warn", "value": 118,
                           "unit": "bpm", "message": "Heart rate above 110 bpm." } ],
              "not_measured": ["blood_pressure", "temperature"],
              "basis": "Threshold rules …" },
  "model": {
    "available": false,
    "reason": "incomplete_measurements",
    "missing_features": ["systolic_bp", "diastolic_bp", "temperature_c"],
    "message": "The model needs heart rate, SpO2, blood pressure and temperature. Missing values are not filled with defaults, so no prediction is produced.",
    "disclaimer": "Demo model trained on a synthetic dataset. Output is not a diagnosis and must not be used for clinical decisions."
  },
  "prediction_id": null
}
```

When all inputs exist, the response serves the stored Random Forest:

```json
"model": {
  "available": true,
  "reason": "served_model_output",
  "missing_features": [],
  "name": "physio-random-forest",
  "version": "1.0.0",
  "method": "RandomForestClassifier, 50 trees, max_depth 10, … (NORMAL=1, ABNORMAL=0)",
  "label": "Healthy",
  "confidence": 0.58,
  "probabilities": { "Asthma": 0.02, "Diabetes Mellitus": 0.21, "Healthy": 0.58,
                     "Heart Disease": 0.17, "Hypertension": 0.02 },
  "label_meaning": "The label the stored model assigns, in the vocabulary of the synthetic dataset …",
  "assumptions": [
    { "field": "sensor_accuracy_pct", "value": 93.0,
      "reason": "The device does not report sensor accuracy. 93.0 is the median of the training data's Data Accuracy column (range 85-100, mean 92.51).",
      "flag": "sensor_accuracy_assumed" }
  ],
  "measured": { "holdout_accuracy": 0.956, "balanced_accuracy": 0.9559,
                "cross_validation_accuracy": 0.9554, "cross_validation_std": 0.0013,
                "majority_class_baseline_accuracy": 0.2028, "holdout_rows": 12000, … },
  "not_a_diagnosis": true,
  "disclaimer": "Demo model trained on a synthetic dataset. …"
}
```

`confidence` is the model's own `predict_proba` maximum. `prediction_id` is a real
id and a row is written to `predictions` with `is_clinical_claim = false`. The four
alert flags the model consumes are rebuilt from the measured values in the encoding
`train.py` used (`NORMAL = 1`, `ABNORMAL = 0`); the old app used the opposite order,
which is what returned "Diabetes Mellitus 50.7%" for a normal reading.

Two decisions here matter more than the shape:

* **The model is not run on incomplete data.** It needs 11 features. If heart
  rate, SpO2, BP or temperature is missing, the API says so and returns
  `prediction_id: null` instead of imputing 120/80 and 36.8 — which is exactly
  what the old app did.
* **One input may be assumed, and never silently.** The ESP32 does not report
  sensor accuracy, so when a reading has none, `sensor_accuracy_pct` is filled with
  the training data's median (93.0), the quality flag `sensor_accuracy_assumed` is
  set, and the `model.assumptions` list says which field was filled, with what
  value and why. A value supplied by the caller is always used and never flagged.
* **No invented confidence.** `confidence` is the model's own max probability
  (`model.predict_proba`), never a number derived from thresholds. The old
  Streamlit app reported "91–98%" by computing a formula over the heart rate and
  calling it confidence; that number does not exist in this contract. The
  threshold rules are returned separately as `triage`, labelled as rules.

If the model service is down, the endpoint returns `503 service_unavailable` with
the reason. It never returns a made-up label.

### 4. Sessions and reports (the rehab record flow)

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| POST | `/sessions` | admin, physio | start a session |
| GET | `/sessions/:id` | admin, physio, own patient | read |
| PATCH | `/sessions/:id` | admin, physio | close it: reps, pain score, notes |
| GET | `/patients/:id/sessions` | admin, physio, own patient | history |
| POST | `/sessions/:id/report` | admin, physio | generate the report for that session |
| POST | `/reports` | admin, physio | generate for an explicit period |
| GET | `/reports/:id` | admin, physio, own patient | full snapshot |
| GET | `/patients/:id/reports` | admin, physio, own patient | list (metadata only) |

```http
POST /api/v1/sessions
{ "patient_id": "…", "exercise": "knee_extension", "started_at": "2026-12-05T09:10:00Z" }

PATCH /api/v1/sessions/…
{ "ended_at": "2026-12-05T09:32:00Z", "reps": 24, "pain_score": 3.5, "notes": "…" }

POST /api/v1/sessions/…/report      →  201 { "id": "…", "summary": { … } }
```

`summary` (frozen into `reports.summary`):

```json
{
  "report_version": 1,
  "patient": {
    "id": "…",
    "full_name": "…",
    "date_of_birth": "1979-04-12",
    "sex": "male",
    "height_cm": 178.0,
    "weight_kg": 82.5,
    "primary_condition": "Post-operative knee rehabilitation",
    "notes": "…"
  },
  "period": { "start": "…", "end": "…" },
  "session": { "exercise": "knee_extension", "reps": 24, "pain_score": 3.5, "notes": "…" },
  "readings": {
    "count": 42,
    "measurement_coverage": { "heart_rate": 1.0, "spo2": 1.0, "blood_pressure": 0.0, "temperature": 0.0 },
    "summary_stats": { "heart_rate": { "count": 42, "min": 61, "max": 118, "mean": 84.2 } },
    "series": [ /* serialized readings, as above */ ]
  },
  "triage_summary": { "flag_counts": { "tachycardia": 3 }, "basis": "Threshold rules …" },
  "data_integrity": {
    "not_measured": ["blood_pressure", "temperature"],
    "notes": ["Blood pressure and temperature are only present when a clinician entered them …"],
    "synthetic_data_present": false
  },
  "clinician_notes": null,
  "model_output_included": false,
  "disclaimer": "This report lists measured values and threshold flags only. It contains no diagnostic model output and is not a medical diagnosis."
}
```

`patient` carries the profile as it stood when the report was generated. A field the
patient record did not hold is `null`, never a default. Reports stored before these
fields were added keep the older two-field shape, so a reader must treat every profile
field except `id` and `full_name` as optional.

PDF is not generated by the API in v1. The report is JSON; the React app already
has jsPDF code and can render it. A `format` column exists so a `pdf` renderer can
be added later without a migration.

### 5. Device ingestion

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| POST | `/device/readings` | `X-Device-Key` | one reading from the ESP32 |
| GET | `/device/me` | `X-Device-Key` | device identity, assigned patient, last seen |

```http
POST /api/v1/device/readings
X-Device-Key: dev_7f3c…            (provisioned by `npm run create-device`)
Content-Type: application/json

{ "device_id": "esp32-physio-01",
  "client_ref": "esp32-physio-01-000412",
  "heart_rate": 78.5,
  "spo2": 97.0,
  "finger_detected": true,
  "recorded_at": "2026-12-05T08:31:02Z" }

201 { "reading_id": "…", "duplicate": false,
      "accepted": { "heart_rate": 78.5, "spo2": 97.0 },
      "ignored": ["temperature_c"],
      "not_measured": ["blood_pressure", "temperature"],
      "triage": { "flags": [], "basis": "Threshold rules …" } }
```

Rules:

* **Partial is normal.** Heart rate and SpO2 are the only things the hardware
  measures. A payload with just those two is a complete, valid device reading.
  `blood_pressure` and `temperature` are recorded as not measured.
* **A temperature from a device is refused** unless it arrives with
  `temperature_source: "external_thermometer"`. The current firmware sends a
  literal `36.8`; accepting it would put a fabricated number into the record. The
  response tells the caller why (`422`, `details[0].path = "temperature_c"`).
* **`0,0` means no finger, not a reading.** The firmware prints `0,0,0` when it has
  no signal. The API rejects `heart_rate <= 0` / `spo2 <= 0` and the firmware
  should skip the POST instead (see `docs/hardware.md`).
* **Retries are idempotent.** `client_ref` is a device-side monotonic counter. A
  repeat returns `200 { "duplicate": true }` with the original reading.
* **Rate limit.** 120 requests/minute per device (in-memory, per instance), `429`
  above it. Real cadence is one POST every few seconds, so this only catches a
  stuck loop.
* **The device cannot read anything.** Its key authorises `POST /device/readings`
  and `GET /device/me` for its own device row. Not patient lists, not other
  patients' readings.
* **Key storage.** Only `sha256(key)` is stored, plus an 8-character prefix for
  identification. A leaked database does not leak device keys.

The firmware change is small: replace the `Serial.println(bpm, 1)` block with an
HTTP POST, keep the serial output for debugging. `docs/hardware.md` has the sketch.

### 6. Audit and health

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| GET | `/audit-log?limit=&action=&entity_type=` | admin | who read or changed what |
| GET | `/health` | public | `{ status, database, ml_service, version }` |

Every mutation writes an audit row in the same transaction: `auth.login`,
`patient.created`, `patient.read`, `patient.updated`, `reading.created`,
`prediction.created`, `session.created`, `session.updated`, `report.created`.
`/health` reports the database and the model service separately so a demo can say
which half is down.

## How the React app moves onto this API

| Today (browser-only) | After |
| --- | --- |
| 60,000-row CSV parsed in the browser, kNN run client-side | readings come from `GET /patients/:id/readings`; the CSV stays as a demo seed (`npm run seed`) |
| ESP32 read over Web Serial | device POSTs to `/device/readings`; the browser never touches the port |
| accounts and patients in `localStorage` | `/auth/login`, `/patients` |
| "diagnosis + 91–98% confidence" computed in the page | `POST /readings/:id/predict`; confidence is the model's own probability, triage flags are labelled as rules |
| jsPDF report generated in the page | `POST /sessions/:id/report` → JSON → jsPDF renders the same layout |
| ECG waveform drawn from `Math.sin` | stays a UI animation; the API has no ECG data and the UI must label it "simulated" |

Pointing the app at the API is one base URL plus a token: `VITE_API_URL`, and an
`Authorization` header on every call.

## What this contract deliberately does not include

* Patient signup or self-registration (an admin creates accounts).
* A PDF renderer, notifications, or a mobile push path.
* Any ECG, blood-pressure, or temperature value the hardware cannot produce.
* Per-clinician scoping of patients (every physio sees every patient today; the
  schema supports adding an assignment table later).

## Implementation notes (v0.1.0)

Where the code differs from the design above, and why:

* **`POST /readings/{id}/predict` never returns a label.** It returns triage flags
  and `model.available: false` with `reason` either `incomplete_measurements`
  (plus `missing_features`) or `not_served_in_v1`. The predictions table exists and
  stays empty; `GET /readings/{id}/predictions` returns `items: []` with a note
  saying so.
* **`prediction.requested` is the audit action** for that endpoint, recording
  `model_available` and the reason.
* **Report period.** With a session and no explicit period, the window is the
  session plus the 60 minutes before it, and `period.basis` says
  `session_window_plus_60m_baseline`. Other values: `explicit_period`, `last_24h`.
  Timestamps in the snapshot are UTC.
* **Reports contain no predictions array** and carry `model_output_included: false`.
* **Email addresses are validated by format only** (`x@y.z`), not by deliverability:
  internal domains such as `physio.local` are legitimate here.
* **CORS** is enabled for `CORS_ORIGINS` (default `http://localhost:5173`), because
  the React app calls the API from the browser. Credentials are off: the token
  travels in an `Authorization` header.
* **Device rate limiting** is in-process (`DEVICE_RATE_LIMIT_PER_MINUTE`, default
  120/min). With more than one API instance it is per instance, which is fine for
  its purpose (catching a stuck loop, not stopping an attack).
* **`GET /device/me`** takes `device_id` as a query parameter plus the
  `X-Device-Key` header, because the key alone cannot identify the row.
