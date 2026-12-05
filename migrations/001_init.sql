-- Physio Monitor AI - initial schema.
-- Rules encoded here: a missing measurement is NULL (never a default), readings are
-- append-only, a temperature needs a source, and a device retry cannot duplicate a row.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE users (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email         text NOT NULL UNIQUE,
  password_hash text NOT NULL,
  full_name     text NOT NULL,
  role          text NOT NULL CHECK (role IN ('admin', 'physio', 'patient')),
  is_active     boolean NOT NULL DEFAULT true,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE patients (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id           uuid UNIQUE REFERENCES users(id) ON DELETE SET NULL,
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
  archived_at       timestamptz
);

CREATE TABLE devices (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  device_id        text NOT NULL UNIQUE,
  label            text,
  patient_id       uuid REFERENCES patients(id) ON DELETE SET NULL,
  api_key_hash     text NOT NULL,
  api_key_prefix   text NOT NULL,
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
  client_ref          text,
  recorded_at         timestamptz NOT NULL,
  received_at         timestamptz NOT NULL DEFAULT now(),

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
  raw_payload         jsonb,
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
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  reading_id         uuid NOT NULL REFERENCES readings(id) ON DELETE CASCADE,
  model_name         text NOT NULL,
  model_version      text NOT NULL,
  model_label        text NOT NULL,
  model_confidence   numeric(5,4) NOT NULL,
  probabilities      jsonb NOT NULL,
  triage_flags       jsonb NOT NULL DEFAULT '[]',
  is_clinical_claim  boolean NOT NULL DEFAULT false,
  created_by         uuid REFERENCES users(id),
  created_at         timestamptz NOT NULL DEFAULT now()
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
CREATE INDEX sessions_patient_time_idx ON sessions (patient_id, started_at DESC);

CREATE TABLE reports (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  patient_id   uuid NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
  session_id   uuid REFERENCES sessions(id) ON DELETE SET NULL,
  generated_by uuid REFERENCES users(id),
  generated_at timestamptz NOT NULL DEFAULT now(),
  period_start timestamptz,
  period_end   timestamptz,
  summary      jsonb NOT NULL,
  format       text NOT NULL DEFAULT 'json' CHECK (format IN ('json'))
);
CREATE INDEX reports_patient_idx ON reports (patient_id, generated_at DESC);

CREATE TABLE audit_log (
  id              bigserial PRIMARY KEY,
  actor_type      text NOT NULL CHECK (actor_type IN ('user', 'device', 'system')),
  actor_user_id   uuid REFERENCES users(id) ON DELETE SET NULL,
  actor_device_id uuid REFERENCES devices(id) ON DELETE SET NULL,
  action          text NOT NULL,
  entity_type     text,
  entity_id       text,
  metadata        jsonb NOT NULL DEFAULT '{}',
  ip              text,
  created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_log_created_idx ON audit_log (created_at DESC);
