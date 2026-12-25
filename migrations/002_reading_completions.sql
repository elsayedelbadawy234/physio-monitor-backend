-- A device reading measures heart rate and SpO2 only. A clinician can complete it
-- afterwards with a cuff reading and a thermometer reading. The completion is a
-- separate row so the reading itself stays immutable and the origin of every value
-- stays visible: the reading keeps what the device sent, the completion keeps what
-- was entered by hand.

CREATE TABLE reading_completions (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  reading_id         uuid NOT NULL UNIQUE REFERENCES readings(id) ON DELETE CASCADE,
  systolic_bp        smallint NOT NULL,
  diastolic_bp       smallint NOT NULL,
  temperature_c      numeric(4,1),
  temperature_source text CHECK (temperature_source IN ('external_thermometer', 'device_sensor_die')),
  notes              text,
  entered_by         uuid REFERENCES users(id),
  created_at         timestamptz NOT NULL DEFAULT now(),

  CONSTRAINT reading_completions_bp_range CHECK (
    systolic_bp BETWEEN 50 AND 300 AND diastolic_bp BETWEEN 20 AND 200
  ),
  CONSTRAINT reading_completions_temp_range CHECK (temperature_c IS NULL OR temperature_c BETWEEN 30 AND 45),
  CONSTRAINT reading_completions_temp_needs_source CHECK (temperature_c IS NULL OR temperature_source IS NOT NULL)
);

CREATE INDEX reading_completions_entered_idx ON reading_completions (created_at DESC);
