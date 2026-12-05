# Physio Monitor AI — data model

Status: implemented in v0.1.0. Stack decision: FastAPI single service with
PostgreSQL (the alternative was a Node API with a separate Python model service;
the schema and the HTTP contract are the same either way).

## Design rules that shaped the schema

1. **A missing measurement is `NULL`, never a default.** The old app filled blood
   pressure with 120/80 and temperature with 36.8, and the firmware prints a
   hardcoded `36.8`. Those numbers went into the model and into the UI as if they
   were measured. Here a value exists only if something measured it.
2. **Every reading says what it is.** `source` (`device` / `manual` / `import` /
   `seed`) and `is_synthetic` travel with the row, and `quality_flags` records what
   is absent.
3. **Readings are append-only.** No UPDATE on `readings`; a correction is a new row.
   Reports are stored snapshots, so a report keeps saying what was true when it was
   generated.
4. **The audit log is append-only and written in the same transaction as the change
   it describes.** A patient record read by staff is logged too.
5. **Nothing in the schema implies a clinical claim.** There is no ECG table, no
   `diagnosis` column. Model output lives in `predictions` with
   `is_clinical_claim = false`.

## Roles and access

| Capability | admin | physio | patient | device |
| --- | --- | --- | --- | --- |
| Manage users | yes | no | no | no |
| List / create / edit patients | yes | yes | no | no |
| Archive a patient | yes | no | no | no |
| Read a patient record | any | any | own only | own assigned patient |
| Enter a reading manually (cuff / thermometer) | yes | yes | no | no |
| Ingest a device reading | - | - | - | yes, write only |
| Request a prediction | yes | yes | no | no |
| Open / close a session | yes | yes | no | no |
| Generate a report | yes | yes | no | no |
| Read reports | any | any | own only | no |
| Read the audit log | yes | no | no | no |

A `patient` user is linked to exactly one `patients` row through
`patients.user_id`. That link is what "own only" means; it is checked in the API,
not inferred from the URL.

## Tables

```sql
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE users (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email         text NOT NULL UNIQUE,          -- stored lowercased by the API
  password_hash text NOT NULL,                 -- bcrypt
  full_name     text NOT NULL,
  role          text NOT NULL CHECK (role IN ('admin', 'physio', 'patient')),
  is_active     boolean NOT NULL DEFAULT true,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE patients (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id           uuid UNIQUE REFERENCES users(id) ON DELETE SET NULL, -- patient login, optional
  full_name         text NOT NULL,
  date_of_birth     date,
  sex               text CHECK (sex IN ('male', 'female', 'other')),
  height_cm         numeric(5,1),
  weight_kg         numeric(5,1),
  primary_condition text,
  notes             text,
  created_by        uuid REFERENCES users(id),
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  archived_at       timestamptz                -- soft delete
);

CREATE TABLE devices (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  device_id        text NOT NULL UNIQUE,       -- what the firmware sends, e.g. "esp32-physio-01"
  label            text,
  patient_id       uuid REFERENCES patients(id) ON DELETE SET NULL,
  api_key_hash     text NOT NULL,              -- sha256 of the device key, never the key
  api_key_prefix   text NOT NULL,              -- first 8 chars, so a key can be identified
  firmware_version text,
  last_seen_at     timestamptz,
  is_active        boolean NOT NULL DEFAULT true,
  created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE readings (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  patient_id          uuid NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
  device_id           uuid REFERENCES devices(id) ON DELETE SET NULL,
  source              text NOT NULL CHECK (source IN ('device', 'manual', 'import', 'seed')),
  client_ref          text,                    -- device-side idempotency key, see below
  recorded_at         timestamptz NOT NULL,
  received_at         timestamptz NOT NULL DEFAULT now(),

  -- measurements: NULL means "not measured", never "normal"
  heart_rate          numeric(5,1),
  spo2                numeric(5,1),
  systolic_bp         smallint,
  diastolic_bp        smallint,
  temperature_c       numeric(4,1),
  temperature_source  text CHECK (temperature_source IN ('external_thermometer', 'device_sensor_die')),
  sensor_accuracy_pct numeric(5,2),
  fall_detected       boolean,
  finger_detected     boolean,

  quality_flags       text[] NOT NULL DEFAULT '{}',
  is_synthetic        boolean NOT NULL,
  raw_payload         jsonb,                   -- exactly what the device sent, for debugging
  created_by          uuid REFERENCES users(id),

  CONSTRAINT readings_has_something CHECK (
    heart_rate IS NOT NULL OR spo2 IS NOT NULL OR systolic_bp IS NOT NULL OR temperature_c IS NOT NULL
  ),
  CONSTRAINT readings_bp_pair CHECK ((systolic_bp IS NULL) = (diastolic_bp IS NULL)),
  CONSTRAINT readings_hr_range CHECK (heart_rate IS NULL OR (heart_rate > 0 AND heart_rate < 300)),
  CONSTRAINT readings_spo2_range CHECK (spo2 IS NULL OR (spo2 BETWEEN 50 AND 100)),
  CONSTRAINT readings_bp_range CHECK (
    systolic_bp IS NULL OR (systolic_bp BETWEEN 50 AND 300 AND diastolic_bp BETWEEN 20 AND 200)
  ),
  CONSTRAINT readings_temp_range CHECK (temperature_c IS NULL OR temperature_c BETWEEN 30 AND 45),
  CONSTRAINT readings_temp_needs_source CHECK (temperature_c IS NULL OR temperature_source IS NOT NULL)
);

CREATE UNIQUE INDEX readings_device_client_ref_key
  ON readings (device_id, client_ref) WHERE client_ref IS NOT NULL;
CREATE INDEX readings_patient_time_idx ON readings (patient_id, recorded_at DESC);

CREATE TABLE predictions (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  reading_id       uuid NOT NULL REFERENCES readings(id) ON DELETE CASCADE,
  model_name       text NOT NULL,
  model_version    text NOT NULL,
  model_label      text NOT NULL,
  model_confidence numeric(5,4) NOT NULL,      -- the model's own max probability
  probabilities    jsonb NOT NULL,             -- {"Asthma": 0.31, ...}
  triage_flags     jsonb NOT NULL DEFAULT '[]',-- threshold flags at prediction time
  is_clinical_claim boolean NOT NULL DEFAULT false,
  created_by       uuid REFERENCES users(id),
  created_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX predictions_reading_idx ON predictions (reading_id, created_at DESC);

CREATE TABLE sessions (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  patient_id   uuid NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
  therapist_id uuid REFERENCES users(id),
  started_at   timestamptz NOT NULL DEFAULT now(),
  ended_at     timestamptz,
  exercise     text,
  reps         integer CHECK (reps IS NULL OR reps >= 0),
  pain_score   numeric(4,1) CHECK (pain_score IS NULL OR pain_score BETWEEN 0 AND 10),
  notes        text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE reports (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  patient_id   uuid NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
  session_id   uuid REFERENCES sessions(id) ON DELETE SET NULL,
  generated_by uuid REFERENCES users(id),
  generated_at timestamptz NOT NULL DEFAULT now(),
  period_start timestamptz,
  period_end   timestamptz,
  summary      jsonb NOT NULL,                 -- frozen snapshot, see api-contract.md
  format       text NOT NULL DEFAULT 'json' CHECK (format IN ('json'))
);

CREATE TABLE audit_log (
  id              bigserial PRIMARY KEY,
  actor_type      text NOT NULL CHECK (actor_type IN ('user', 'device', 'system')),
  actor_user_id   uuid REFERENCES users(id) ON DELETE SET NULL,
  actor_device_id uuid REFERENCES devices(id) ON DELETE SET NULL,
  action          text NOT NULL,               -- auth.login, patient.read, reading.created, ...
  entity_type     text,
  entity_id       text,
  metadata        jsonb NOT NULL DEFAULT '{}',
  ip              text,
  created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_log_created_idx ON audit_log (created_at DESC);

CREATE TABLE schema_migrations (
  version    text PRIMARY KEY,
  applied_at timestamptz NOT NULL DEFAULT now()
);
```

## Partial readings, concretely

The hardware is an ESP32 with a MAX30102: it measures heart rate and SpO2. It has
no blood-pressure sensor, no ECG electrode and no thermometer — the current
firmware prints `bpm,spo2,36.8` where `36.8` is a literal constant in the sketch.
So a real device reading is:

```json
{
  "device_id": "esp32-physio-01",
  "client_ref": "esp32-physio-01-000412",
  "heart_rate": 78.5,
  "spo2": 97.0,
  "sensor_accuracy_pct": null,
  "finger_detected": true,
  "recorded_at": "2026-12-05T08:31:02Z"
}
```

and it is stored with `systolic_bp`, `diastolic_bp`, `temperature_c` = `NULL`,
`source = 'device'`, `is_synthetic = false`, and
`quality_flags = {blood_pressure_not_measured, temperature_not_measured, sensor_accuracy_missing}`.

Rules the API enforces:

* **At least one measurement is required.** `heart_rate` or `spo2` for a device
  reading; any one of the four for a manual reading. The CHECK constraint backs this.
* **Blood pressure is all-or-nothing.** A cuff gives systolic and diastolic
  together; a lone systolic value is rejected.
* **Temperature needs a source.** `temperature_c` without `temperature_source` is
  rejected with a 422 that explains the hardcoded 36.8. This is the one place where
  a "helpful" default would recreate the original bug.
* **Unknown fields are dropped, not stored.** `raw_payload` keeps exactly what the
  device sent so a firmware change is debuggable.
* **Idempotency.** Devices retry on flaky WiFi. `client_ref` is unique per device,
  so a retried POST returns the existing reading (`201` first time, `200` with
  `duplicate: true` after) instead of a second row.
* **Out-of-range values are rejected, not clamped.** HR 300 bpm is a sensor fault,
  and silently clamping it would hide the fault.

## What a report snapshot contains

A report is the JSON in `reports.summary`, built once and never recomputed:

* patient identity and the reporting period;
* the session it belongs to (if any): exercise, reps, pain score, notes;
* reading count, first/last timestamp, per-metric min/max/mean, and
  **measurement coverage** — the fraction of readings that actually carried each
  field, so "no blood pressure" is visible as `0.0` instead of an empty chart;
* the triage flag counts, labelled as threshold rules;
* the predictions made on those readings, with the model name and version;
* `data_integrity`: which fields were not measured and why, plus whether synthetic
  data is present;
* the disclaimer string.

PDF rendering is deliberately out of scope for the first version: the report is
JSON, and the React app can render it with the jsPDF code it already has. Storing
HTML or PDF bytes in Postgres would freeze the layout and make the record harder to
audit.

## Open questions for the stack decision

Resolved: FastAPI single service. The tables did not change with the choice. What
it means in practice:

* One process and one deploy; the model can later load in-process, with no network
  hop between API and model.
* The model boundary is still an explicit seam (`app/services/model_boundary.py`)
  holding the 11-feature contract, including the fact that the training script
  encoded alert columns as `NORMAL=1, ABNORMAL=0`. Keeping it separate means a
  future Node service or a separate model service can replace it without touching
  the API layer.
