-- The rehabilitation agent. Every run is a recorded sequence of tool calls, so what
-- the agent looked at, what it concluded and what it proposed can be read back later.
-- Anything medical it proposes stays a draft until a clinician approves it.

CREATE TABLE agent_runs (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  patient_id   uuid NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
  session_id   uuid REFERENCES sessions(id) ON DELETE SET NULL,
  trigger      text NOT NULL CHECK (trigger IN ('manual', 'session_close', 'reading_completed', 'scheduled')),
  status       text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'completed', 'failed')),
  alert_level  text CHECK (alert_level IN ('info', 'attention', 'urgent')),
  summary      text,
  findings     jsonb NOT NULL DEFAULT '[]',
  metrics      jsonb NOT NULL DEFAULT '{}',
  error        text,
  created_by   uuid REFERENCES users(id),
  created_at   timestamptz NOT NULL DEFAULT now(),
  finished_at  timestamptz
);
CREATE INDEX agent_runs_patient_idx ON agent_runs (patient_id, created_at DESC);

CREATE TABLE agent_steps (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id     uuid NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
  position   integer NOT NULL,
  tool       text NOT NULL,
  title      text NOT NULL,
  detail     text,
  status     text NOT NULL DEFAULT 'ok' CHECK (status IN ('ok', 'skipped', 'error')),
  data       jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX agent_steps_run_idx ON agent_steps (run_id, position);

CREATE TABLE agent_proposals (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  run_id      uuid NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
  patient_id  uuid NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
  kind        text NOT NULL CHECK (kind IN ('follow_up', 'session_plan', 'report_draft', 'complete_reading')),
  title       text NOT NULL,
  body        text NOT NULL,
  payload     jsonb NOT NULL DEFAULT '{}',
  status      text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'dismissed')),
  report_id   uuid REFERENCES reports(id) ON DELETE SET NULL,
  decided_by  uuid REFERENCES users(id),
  decided_at  timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX agent_proposals_run_idx ON agent_proposals (run_id, created_at);
CREATE INDEX agent_proposals_pending_idx ON agent_proposals (patient_id, status);
