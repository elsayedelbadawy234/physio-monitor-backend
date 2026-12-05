"""Seed a demo dataset: three accounts, two patients, one device, readings, a session
and a report.

Everything it writes is marked synthetic where it stands in for real measurements.
The device key is printed once; only its hash is stored.

Usage:
    python -m scripts.migrate && python -m scripts.seed
"""
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from psycopg import connect
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import config  # noqa: E402
from app.domain.readings import build_quality_flags  # noqa: E402
from app.security import hash_device_key, hash_password  # noqa: E402
from app.services.reports import create_report  # noqa: E402

USERS = [
    ("admin@physio.local", "Admin12345!", "Amgad Hassan", "admin"),
    ("physio@physio.local", "Physio12345!", "Salma Therapist", "physio"),
    ("patient@physio.local", "Patient12345!", "Mona Adel", "patient"),
]


def upsert_user(conn, email: str, password: str, full_name: str, role: str) -> dict:
    row = conn.execute("SELECT * FROM users WHERE email = %s", (email,)).fetchone()
    if row:
        return row
    return conn.execute(
        """INSERT INTO users (email, password_hash, full_name, role)
           VALUES (%s, %s, %s, %s) RETURNING *""",
        (email, hash_password(password), full_name, role),
    ).fetchone()


def insert_reading(conn, patient_id, device_id, values: dict) -> dict:
    flags = build_quality_flags(values, source=values["source"])
    return conn.execute(
        """INSERT INTO readings
             (patient_id, device_id, source, recorded_at, heart_rate, spo2, systolic_bp,
              diastolic_bp, temperature_c, temperature_source, sensor_accuracy_pct,
              fall_detected, finger_detected, quality_flags, is_synthetic)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
        (
            patient_id,
            device_id,
            values["source"],
            values["recorded_at"],
            values.get("heart_rate"),
            values.get("spo2"),
            values.get("systolic_bp"),
            values.get("diastolic_bp"),
            values.get("temperature_c"),
            values.get("temperature_source"),
            values.get("sensor_accuracy_pct"),
            values.get("fall_detected"),
            values.get("finger_detected"),
            flags,
            values.get("is_synthetic", True),
        ),
    ).fetchone()


def main() -> None:
    with connect(config.database_url, row_factory=dict_row) as conn:
        existing = conn.execute("SELECT count(*) AS n FROM patients").fetchone()["n"]
        if existing:
            print(f"{existing} patient(s) already present - seed skipped. Drop the database to reseed.")
            return

        users = {role: upsert_user(conn, email, password, name, role) for email, password, name, role in USERS}
        patient_user = users["patient"]
        physio = users["physio"]

        mona = conn.execute(
            """INSERT INTO patients (full_name, date_of_birth, sex, height_cm, weight_kg,
                                     primary_condition, user_id, created_by)
               VALUES ('Mona Adel', '1998-04-12', 'female', 165, 62, 'post-op knee rehab', %s, %s)
               RETURNING *""",
            (patient_user["id"], physio["id"]),
        ).fetchone()
        youssef = conn.execute(
            """INSERT INTO patients (full_name, date_of_birth, sex, height_cm, weight_kg,
                                     primary_condition, created_by)
               VALUES ('Youssef Ibrahim', '1985-09-30', 'male', 178, 84, 'shoulder impingement', %s)
               RETURNING *""",
            (physio["id"],),
        ).fetchone()

        device_key = f"dev_{secrets.token_urlsafe(24)}"
        device = conn.execute(
            """INSERT INTO devices (device_id, label, patient_id, api_key_hash, api_key_prefix)
               VALUES ('esp32-physio-01', 'Demo ESP32 + MAX30102', %s, %s, %s) RETURNING *""",
            (mona["id"], hash_device_key(device_key), device_key[:8]),
        ).fetchone()

        now = datetime.now(timezone.utc)
        for index in range(12):
            recorded = now - timedelta(hours=3 * (12 - index))
            insert_reading(
                conn,
                mona["id"],
                device["id"],
                {
                    "source": "device",
                    "recorded_at": recorded,
                    "heart_rate": 72 + (index % 5) * 3,
                    "spo2": 97.0 if index % 4 else 95.5,
                    "finger_detected": True,
                    "is_synthetic": True,
                },
            )

        for hours_ago, systolic, diastolic, temp in ((20, 128, 82, 37.1), (4, 134, 86, 37.4)):
            insert_reading(
                conn,
                mona["id"],
                None,
                {
                    "source": "manual",
                    "recorded_at": now - timedelta(hours=hours_ago),
                    "heart_rate": 78,
                    "spo2": 98,
                    "systolic_bp": systolic,
                    "diastolic_bp": diastolic,
                    "temperature_c": temp,
                    "temperature_source": "external_thermometer",
                    "sensor_accuracy_pct": 95,
                    "is_synthetic": True,
                },
            )

        session = conn.execute(
            """INSERT INTO sessions (patient_id, therapist_id, started_at, ended_at, exercise, reps, pain_score, notes)
               VALUES (%s, %s, %s, %s, 'knee_extension', 24, 3.5, 'Tolerated well; mild pain at end range.')
               RETURNING *""",
            (mona["id"], physio["id"], now - timedelta(hours=2), now - timedelta(hours=1, minutes=40)),
        ).fetchone()

        report = create_report(
            conn,
            patient_id=str(mona["id"]),
            session_id=str(session["id"]),
            period_start=None,
            period_end=None,
            notes=session["notes"],
            user=physio,
            ip="127.0.0.1",
        )

    print("Seeded:")
    print("  admin@physio.local / Admin12345!      (role admin)")
    print("  physio@physio.local / Physio12345!    (role physio)")
    print("  patient@physio.local / Patient12345!  (role patient, linked to Mona Adel)")
    print(f"  patients: Mona Adel ({mona['id']}), Youssef Ibrahim ({youssef['id']})")
    print(f"  device esp32-physio-01 -> X-Device-Key: {device_key}")
    print(f"  readings: 14 (12 device, 2 manual), session {session['id']}, report {report['id']}")
    print("  every seeded reading and report is marked synthetic")


if __name__ == "__main__":
    main()
