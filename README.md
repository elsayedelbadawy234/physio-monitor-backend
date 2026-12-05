# Physio Monitor AI — backend (v0.1.0)

The API behind Physio Monitor AI: accounts and roles, patients, a device ingestion
path for the ESP32, rehabilitation sessions, and a JSON report snapshot. It replaces
what the React app currently does in the browser (localStorage accounts, a 60,000-row
CSV parsed client-side, Web Serial) and what the old Streamlit app kept in SQLite.

**What this milestone is:** a working educational telemetry slice.
**What it is not:** a diagnostic system. It serves the stored model's output and says
in every response that could be mistaken for a diagnosis that it is not one.

Read `docs/data-model.md`, `docs/api-contract.md` and `docs/hardware.md` next.

## Honesty rules this code enforces

1. **A missing measurement is `NULL`, never a default.** The old app filled blood
   pressure with 120/80 and temperature with 36.8; the firmware prints a hardcoded
   `36.8` for temperature. None of those numbers can enter this database.
2. **`temperature_c` requires `temperature_source`.** A device that sends a
   temperature without saying where it came from gets a `422` explaining why.
3. **Blood pressure is all-or-nothing.** A lone systolic is rejected by the API and
   by a CHECK constraint.
4. **The model is served, and labelled as what it is.** `POST /readings/{id}/predict`
   returns the threshold flags plus the stored Random Forest's output, with
   `not_a_diagnosis: true`, the measured accuracy beside it, and no label when a
   measurement is missing. It never imputes values to make the model run; the one
   input the device cannot supply (sensor accuracy) is filled with the dataset
   median and listed in `model.assumptions` with the flag `sensor_accuracy_assumed`.
5. **Reports contain no model output** and carry a disclaimer saying so.
6. **No ECG.** There is no ECG sensor and no ECG endpoint.

## Stack

| Piece | Choice | Why |
| --- | --- | --- |
| API | Python 3.10+ / FastAPI | one service, the model can load in-process later |
| Database | PostgreSQL 14+ | relational records with constraints; JSONB for the report snapshot |
| DB access | psycopg 3, raw SQL, no ORM | the schema is small and the SQL stays readable |
| Auth | JWT (HS256) for people, `X-Device-Key` (sha256-stored) for devices | |
| Migrations | plain `.sql` files + `scripts/migrate.py` | no framework to learn; one file per change |

## Run it from a clean checkout

```bash
# 1. dependencies
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. a database (any local PostgreSQL 14+)
createdb physio_monitor

# 3. configuration
cp .env.example .env          # then set JWT_SECRET to something long and random

# 4. schema + demo data
python -m scripts.migrate
python -m scripts.seed        # prints the demo accounts and one device key

# 5. run
python -m uvicorn app.main:app --reload --port 4000
# interactive docs: http://127.0.0.1:4000/docs
# health:          http://127.0.0.1:4000/api/v1/health
```

With Docker instead of a local PostgreSQL:

```bash
docker compose up --build     # api on :4000, postgres on :5432, migrations run first
```

The compose file is provided but has not been run here (no Docker in this
environment). The local-PostgreSQL path above is the one that has been exercised
end to end.

### Tests

```bash
createdb physio_test
TEST_DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/physio_test pytest -q
```

26 tests run the real app against a real PostgreSQL database: auth and role gates,
patient scoping, device ingestion (partial readings, idempotent retries, refused
temperature, key checks), manual-entry validation, the database CHECK constraint,
the prediction boundary, the report snapshot, and the audit trail including its
rollback behaviour.

## Seeded demo data

`python -m scripts.seed` creates, and prints:

| Account | Password | Role |
| --- | --- | --- |
| `admin@physio.local` | `Admin12345!` | admin |
| `physio@physio.local` | `Physio12345!` | physio |
| `patient@physio.local` | `Patient12345!` | patient (linked to Mona Adel) |

Plus two patients, one device (`esp32-physio-01`, key printed once), 14 readings
(12 device, 2 manual), one closed session and one report. Every seeded reading and
report is marked `is_synthetic: true`.

Change these passwords before showing the system to anyone outside the team.

## Endpoints

Base path `/api/v1`. Full request/response examples: `docs/api-contract.md`.

| Method | Path | Role |
| --- | --- | --- |
| POST | `/auth/login` | public |
| GET | `/auth/me` | any |
| POST | `/auth/change-password` | any |
| GET/POST | `/users` | admin |
| PATCH | `/users/{id}` | admin |
| GET/POST | `/patients` | staff (patients see only themselves) |
| GET/PATCH | `/patients/{id}` | staff; patient: own |
| DELETE | `/patients/{id}` | admin (soft delete) |
| GET | `/patients/{id}/readings`, `/patients/{id}/readings/latest` | staff; patient: own |
| POST | `/patients/{id}/readings` | staff (cuff / thermometer entry) |
| GET | `/readings/{id}` | staff; patient: own |
| POST | `/readings/{id}/predict` | staff |
| GET | `/readings/{id}/predictions` | staff; patient: own |
| POST | `/device/readings` | device key |
| GET | `/device/me` | device key |
| POST | `/sessions`, `PATCH /sessions/{id}` | staff |
| POST | `/sessions/{id}/report`, `POST /reports` | staff |
| GET | `/reports/{id}`, `/patients/{id}/reports` | staff; patient: own |
| GET | `/audit-log` | admin |
| GET | `/health` | public |

## How the device path works

```
ESP32 (MAX30102) --HTTP POST--> /api/v1/device/readings --+--> readings (heart_rate, spo2)
                                                          +--> quality_flags: blood_pressure_not_measured,
                                                              temperature_not_measured
```

* The device authenticates with `X-Device-Key`; only its sha256 is stored.
* A payload with just heart rate and SpO2 is complete. That is everything the
  hardware measures.
* `client_ref` makes retries idempotent: the same reference returns the existing
  reading with `duplicate: true` instead of a second row.
* `0,0` (the firmware's "no finger" line) is rejected rather than stored as a
  reading of zero.
* The firmware patch lives in `docs/hardware.md`. **It has not been flashed or
  tested on hardware.**

## Pointing the React app at it

```ts
// .env in the frontend
VITE_API_URL=http://127.0.0.1:4000/api/v1
```

```ts
const res = await fetch(`${import.meta.env.VITE_API_URL}/auth/login`, {
  method: 'POST',
  headers: { 'content-type': 'application/json' },
  body: JSON.stringify({ email, password }),
});
const { token } = await res.json();
// then: headers: { authorization: `Bearer ${token}` } on every request
```

CORS is open for `http://localhost:5173` by default; set `CORS_ORIGINS` (comma
separated) for anything else. What moves where:

| In the browser today | After |
| --- | --- |
| 60,000-row CSV + client-side kNN | `GET /patients/{id}/readings` (the CSV can stay as a demo import) |
| ESP32 over Web Serial | the device posts to `/device/readings`; the page never opens the port |
| accounts and patients in `localStorage` | `/auth/login`, `/patients` |
| "diagnosis + 91-98% confidence" computed in the page | `POST /readings/{id}/predict` returns flags, and explicitly no model label |
| jsPDF report built from page state | `POST /sessions/{id}/report` returns the snapshot; jsPDF renders it |
| sine-wave "ECG" | stays a UI animation; label it simulated, the API has no ECG |

## Configuration

| Variable | Default | Notes |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql://postgres:postgres@127.0.0.1:5432/physio_monitor` | required in production |
| `JWT_SECRET` | dev-only fallback with a warning | **required** when `ENV=production` |
| `JWT_EXPIRES_MINUTES` | `720` | token lifetime |
| `PORT` | `4000` | |
| `CORS_ORIGINS` | `http://localhost:5173` | comma separated |
| `DEVICE_RATE_LIMIT_PER_MINUTE` | `120` | per device, per process |
| `BCRYPT_ROUNDS` | `10` | |

## Deliberately left for the next milestone

* **Serving the model.** `app/services/model_boundary.py` holds the feature contract
  and the encoding trap (the stored model has `NORMAL=1, ABNORMAL=0`). Wiring it in
  needs a decision about what a prediction is allowed to say in the UI.
* **PDF rendering.** The report is JSON on purpose; the frontend renders it.
* **Per-physio patient assignment.** Any staff member can see any patient today.
* **Refresh tokens, password reset, email verification.**
* **Device offline buffering** and a FreeRTOS task for the HTTP POST.
* **Structured logging and metrics.** `uvicorn` access logs only.
* **Deployment**: no Dockerfile for production, no TLS termination, no backups.
