"""End-to-end tests against a real PostgreSQL database and the real app."""
import uuid

import psycopg
import pytest

from app.security import hash_device_key
from tests.conftest import auth, login, make_user


def create_patient(client, headers, name="Mona Adel", **extra):
    response = client.post("/api/v1/patients", headers=headers, json={"full_name": name, **extra})
    assert response.status_code == 201, response.text
    return response.json()


def create_device(db, patient_id, device_id="esp32-test-01"):
    key = f"dev_{uuid.uuid4().hex}"
    db.execute(
        """INSERT INTO devices (device_id, patient_id, api_key_hash, api_key_prefix)
           VALUES (%s, %s, %s, %s)""",
        (device_id, patient_id, hash_device_key(key), key[:8]),
    )
    db.commit()
    return key


def device_post(client, key, **payload):
    body = {"device_id": "esp32-test-01", **payload}
    return client.post("/api/v1/device/readings", json=body, headers={"X-Device-Key": key})


def test_health_reports_database_and_no_model_service(client):
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["database"] == "up"
    assert body["model_service"] == "served_model_output"
    assert body["model"]["loaded"] is True


def test_login_rejects_wrong_password(client, db):
    make_user(db, "physio@test.local", "Physio12345!", "physio")
    db.commit()
    response = client.post(
        "/api/v1/auth/login", json={"email": "physio@test.local", "password": "wrong-password"}
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_login_and_me(client, db):
    make_user(db, "physio@test.local", "Physio12345!", "physio", "Salma")
    db.commit()
    token = login(client, "physio@test.local", "Physio12345!")
    me = client.get("/api/v1/auth/me", headers=auth(token))
    assert me.status_code == 200
    assert me.json()["role"] == "physio"
    assert me.json()["full_name"] == "Salma"


def test_missing_token_is_401(client):
    assert client.get("/api/v1/patients").status_code == 401


def test_patient_cannot_manage_users_or_create_patients(client, db, patient_user):
    token = login(client, "patient@test.local", "Patient12345!")
    assert client.get("/api/v1/users", headers=auth(token)).status_code == 403
    assert (
        client.post("/api/v1/patients", headers=auth(token), json={"full_name": "X Y"}).status_code
        == 403
    )


def test_physio_cannot_archive_or_list_users(client, physio):
    patient = create_patient(client, physio)
    assert client.delete(f"/api/v1/patients/{patient['id']}", headers=physio).status_code == 403
    assert client.get("/api/v1/users", headers=physio).status_code == 403


def test_admin_can_create_user_and_archive_patient(client, admin, physio):
    created = client.post(
        "/api/v1/users",
        headers=admin,
        json={
            "email": "new@test.local",
            "password": "NewPass123!",
            "full_name": "New Person",
            "role": "physio",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["role"] == "physio"

    patient = create_patient(client, physio)
    archived = client.delete(f"/api/v1/patients/{patient['id']}", headers=admin)
    assert archived.status_code == 200
    assert archived.json()["archived"] is True


def test_patient_role_is_scoped_to_own_record(client, db, physio, patient_user):
    own = create_patient(client, physio, "Own Patient", user_id=str(patient_user["id"]))
    other = create_patient(client, physio, "Other Patient")

    token = login(client, "patient@test.local", "Patient12345!")
    assert client.get(f"/api/v1/patients/{own['id']}", headers=auth(token)).status_code == 200
    assert client.get(f"/api/v1/patients/{other['id']}", headers=auth(token)).status_code == 403
    listed = client.get("/api/v1/patients", headers=auth(token))
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["items"]] == [own["id"]]


def test_device_partial_reading_is_accepted_with_nulls(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])

    response = device_post(client, key, heart_rate=78.5, spo2=97.0, finger_detected=True)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["duplicate"] is False
    assert body["accepted"]["heart_rate"] == 78.5
    assert body["accepted"]["spo2"] == 97.0
    reading = body["reading"]
    assert reading["systolic_bp"] is None
    assert reading["diastolic_bp"] is None
    assert reading["temperature_c"] is None
    assert reading["is_synthetic"] is False
    assert "blood_pressure_not_measured" in reading["quality_flags"]
    assert "temperature_not_measured" in reading["quality_flags"]
    assert body["not_measured"] == ["blood_pressure", "temperature"]

    latest = client.get(f"/api/v1/patients/{patient['id']}/readings/latest", headers=physio)
    assert latest.status_code == 200
    assert latest.json()["reading"]["heart_rate"] == 78.5


def test_device_retry_with_same_client_ref_does_not_duplicate(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])

    first = device_post(client, key, client_ref="esp32-test-01-1", heart_rate=80, spo2=98)
    second = device_post(client, key, client_ref="esp32-test-01-1", heart_rate=80, spo2=98)
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["duplicate"] is True
    assert second.json()["reading_id"] == first.json()["reading_id"]
    assert db.execute("SELECT count(*) AS n FROM readings").fetchone()["n"] == 1


def test_device_key_is_required_and_checked(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])

    no_key = client.post("/api/v1/device/readings", json={"device_id": "esp32-test-01", "heart_rate": 80})
    assert no_key.status_code == 401
    assert device_post(client, "dev_wrong", heart_rate=80, spo2=97).status_code == 401
    assert device_post(client, key, heart_rate=80, spo2=97).status_code == 201


def test_device_temperature_requires_an_explicit_source(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])

    refused = device_post(client, key, heart_rate=80, spo2=97, temperature_c=36.8)
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "unprocessable"
    assert "temperature_source" in str(refused.json()["error"]["details"])

    accepted = device_post(
        client,
        key,
        heart_rate=80,
        spo2=97,
        temperature_c=37.2,
        temperature_source="external_thermometer",
    )
    assert accepted.status_code == 201
    assert accepted.json()["reading"]["temperature_c"] == 37.2


def test_device_reading_without_heart_rate_or_spo2_is_rejected(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    assert device_post(client, key, fall_detected=True).status_code == 422


def test_device_key_cannot_read_patient_records(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    response = client.get(f"/api/v1/patients/{patient['id']}", headers={"X-Device-Key": key})
    assert response.status_code == 401


def test_manual_reading_accepts_cuff_and_thermometer(client, physio):
    patient = create_patient(client, physio)
    response = client.post(
        f"/api/v1/patients/{patient['id']}/readings",
        headers=physio,
        json={
            "heart_rate": 76,
            "spo2": 98,
            "systolic_bp": 128,
            "diastolic_bp": 82,
            "temperature_c": 37.1,
            "temperature_source": "external_thermometer",
            "sensor_accuracy_pct": 95,
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["source"] == "manual"
    assert body["is_synthetic"] is False
    assert "manual_entry" in body["quality_flags"]
    assert body["not_measured_notes"] == []


def test_lone_systolic_and_unsourced_temperature_are_rejected(client, physio):
    patient = create_patient(client, physio)
    lone = client.post(
        f"/api/v1/patients/{patient['id']}/readings", headers=physio, json={"systolic_bp": 130}
    )
    assert lone.status_code == 422
    unsourced = client.post(
        f"/api/v1/patients/{patient['id']}/readings", headers=physio, json={"temperature_c": 37.0}
    )
    assert unsourced.status_code == 422
    empty = client.post(f"/api/v1/patients/{patient['id']}/readings", headers=physio, json={})
    assert empty.status_code == 422


def test_database_refuses_lone_systolic_directly(client, db, physio):
    patient = create_patient(client, physio)
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute(
            """INSERT INTO readings (patient_id, source, recorded_at, systolic_bp, is_synthetic)
               VALUES (%s, 'manual', now(), 130, false)""",
            (patient["id"],),
        )
    db.rollback()


def test_predict_on_device_reading_reports_missing_features_and_no_label(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    reading = device_post(client, key, heart_rate=118, spo2=94).json()["reading"]

    response = client.post(f"/api/v1/readings/{reading['id']}/predict", headers=physio)
    assert response.status_code == 200
    body = response.json()
    assert body["prediction_id"] is None
    assert body["model"]["available"] is False
    assert body["model"]["reason"] == "incomplete_measurements"
    assert body["model"]["missing_features"] == ["systolic_bp", "diastolic_bp", "temperature_c"]
    # The device does not report sensor accuracy, so that one input is filled and flagged.
    flags = [item["flag"] for item in body["model"]["assumptions"]]
    assert flags == ["sensor_accuracy_assumed"]
    assert body["model"]["assumptions"][0]["field"] == "sensor_accuracy_pct"
    assert body["model"]["disclaimer"]
    assert "label" not in body["model"]
    codes = [flag["code"] for flag in body["triage"]["flags"]]
    assert "low_spo2" in codes and "tachycardia" in codes


def complete_reading(client, headers, **values):
    patient = create_patient(client, headers)
    payload = {
        "heart_rate": 76,
        "spo2": 98,
        "systolic_bp": 120,
        "diastolic_bp": 80,
        "temperature_c": 36.9,
        "temperature_source": "external_thermometer",
        "sensor_accuracy_pct": 97,
    }
    payload.update(values)
    response = client.post(
        f"/api/v1/patients/{patient['id']}/readings", headers=headers, json=payload
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_predict_on_complete_reading_serves_the_stored_model(client, physio):
    reading = complete_reading(client, physio)

    body = client.post(f"/api/v1/readings/{reading['id']}/predict", headers=physio).json()
    model = body["model"]
    assert model["available"] is True
    assert model["reason"] == "served_model_output"
    assert model["missing_features"] == []
    assert model["name"] == "physio-random-forest"
    assert model["version"]
    assert model["label"] in model["probabilities"]
    assert 0.0 < model["confidence"] <= 1.0
    assert abs(sum(model["probabilities"].values()) - 1.0) < 0.01
    assert model["not_a_diagnosis"] is True
    assert model["disclaimer"]
    assert model["measured"]["holdout_accuracy"] > model["measured"]["majority_class_baseline_accuracy"]
    assert body["prediction_id"]

    listed = client.get(f"/api/v1/readings/{reading['id']}/predictions", headers=physio).json()
    assert listed["count"] == 1
    assert listed["items"][0]["id"] == body["prediction_id"]
    assert listed["items"][0]["is_clinical_claim"] is False


def test_a_normal_reading_is_not_a_disease(client, physio):
    """The regression this wiring fix exists for.

    The old app built the four alert flags with normal=0 while train.py encoded
    NORMAL=1, and this reading came back as "Diabetes Mellitus 50.7%".
    """
    reading = complete_reading(client, physio)
    model = client.post(f"/api/v1/readings/{reading['id']}/predict", headers=physio).json()["model"]
    assert model["label"] == "Healthy"
    # 58% here, not 99%: 120/80 sits just outside the Healthy band in the synthetic
    # data (110-119 / 70-79), so the forest is unsure. It is still not a disease.
    assert model["confidence"] > 0.5


def test_an_abnormal_reading_does_not_come_back_healthy(client, physio):
    reading = complete_reading(client, physio, heart_rate=118, spo2=88, temperature_c=38.4)
    model = client.post(f"/api/v1/readings/{reading['id']}/predict", headers=physio).json()["model"]
    assert model["available"] is True
    assert model["label"] != "Healthy"


def test_alert_flags_use_the_encoding_the_model_was_trained_with():
    from app.services import model_boundary

    assert (model_boundary.ALERT_NORMAL, model_boundary.ALERT_ABNORMAL) == (1, 0)
    normal = {"heart_rate": 76, "spo2": 98, "systolic_bp": 120, "diastolic_bp": 80, "temperature_c": 36.9}
    assert model_boundary.alert_flags(normal) == [1, 1, 1, 1]
    abnormal = {"heart_rate": 118, "spo2": 88, "systolic_bp": 150, "diastolic_bp": 95, "temperature_c": 38.4}
    assert model_boundary.alert_flags(abnormal) == [0, 0, 0, 0]


def test_a_reading_without_sensor_accuracy_is_served_with_the_assumption_flagged(client, physio):
    patient = create_patient(client, physio)
    reading = client.post(
        f"/api/v1/patients/{patient['id']}/readings",
        headers=physio,
        json={
            "heart_rate": 76,
            "spo2": 98,
            "systolic_bp": 120,
            "diastolic_bp": 80,
            "temperature_c": 36.9,
            "temperature_source": "external_thermometer",
        },
    ).json()

    model = client.post(f"/api/v1/readings/{reading['id']}/predict", headers=physio).json()["model"]
    assert model["available"] is True
    assert model["label"] == "Healthy"
    assert model["assumptions"] == [
        {
            "field": "sensor_accuracy_pct",
            "value": 93.0,
            "reason": model["assumptions"][0]["reason"],
            "flag": "sensor_accuracy_assumed",
        }
    ]
    assert "median" in model["assumptions"][0]["reason"]


def test_a_supplied_sensor_accuracy_is_used_and_not_flagged(client, physio):
    reading = complete_reading(client, physio, sensor_accuracy_pct=88)
    model = client.post(f"/api/v1/readings/{reading['id']}/predict", headers=physio).json()["model"]
    assert model["available"] is True
    assert model["assumptions"] == []


def test_predict_refuses_to_run_without_the_artefact(client, physio, monkeypatch):
    from app.services import model_boundary

    monkeypatch.setattr(model_boundary, "MODEL_FILE", model_boundary.DATA_DIR / "missing.pkl")
    monkeypatch.setattr(model_boundary, "_loaded", None)
    monkeypatch.setattr(model_boundary, "_failure", None)
    reading = complete_reading(client, physio)
    body = client.post(f"/api/v1/readings/{reading['id']}/predict", headers=physio).json()
    assert body["model"]["available"] is False
    assert body["model"]["reason"] == "model_artifact_unavailable"
    assert body["prediction_id"] is None


def test_patient_cannot_request_a_prediction(client, db, physio, patient_user):
    patient = create_patient(client, physio, "Own Patient", user_id=str(patient_user["id"]))
    reading = client.post(
        f"/api/v1/patients/{patient['id']}/readings",
        headers=physio,
        json={"heart_rate": 70, "spo2": 98},
    ).json()
    token = login(client, "patient@test.local", "Patient12345!")
    assert (
        client.post(f"/api/v1/readings/{reading['id']}/predict", headers=auth(token)).status_code
        == 403
    )


def test_session_report_snapshot_marks_what_was_not_measured(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    for index in range(3):
        device_post(client, key, client_ref=f"ref-{index}", heart_rate=80 + index, spo2=97)

    session = client.post(
        "/api/v1/sessions",
        headers=physio,
        json={"patient_id": patient["id"], "exercise": "knee_extension"},
    )
    assert session.status_code == 201, session.text
    session_id = session.json()["id"]

    closed = client.patch(
        f"/api/v1/sessions/{session_id}",
        headers=physio,
        json={"reps": 24, "pain_score": 3.5, "notes": "Tolerated well."},
    )
    assert closed.status_code == 200
    assert closed.json()["reps"] == 24

    report = client.post(f"/api/v1/sessions/{session_id}/report", headers=physio)
    assert report.status_code == 201, report.text
    summary = report.json()["summary"]
    assert summary["readings"]["count"] == 3
    assert summary["readings"]["measurement_coverage"] == {
        "heart_rate": 1.0,
        "spo2": 1.0,
        "blood_pressure": 0.0,
        "temperature": 0.0,
    }
    assert summary["data_integrity"]["not_measured"] == ["blood_pressure", "temperature"]
    assert summary["model_output_included"] is False
    assert "no diagnostic" in summary["disclaimer"].lower()
    assert summary["session"]["reps"] == 24

    fetched = client.get(f"/api/v1/reports/{report.json()['id']}", headers=physio)
    assert fetched.status_code == 200
    assert fetched.json()["summary"]["readings"]["count"] == 3

    listed = client.get(f"/api/v1/patients/{patient['id']}/reports", headers=physio)
    assert listed.json()["count"] == 1
    assert "summary" not in listed.json()["items"][0]


def test_report_for_explicit_period(client, physio):
    patient = create_patient(client, physio)
    response = client.post(
        "/api/v1/reports",
        headers=physio,
        json={"patient_id": patient["id"], "notes": "No readings in this window."},
    )
    assert response.status_code == 201, response.text
    summary = response.json()["summary"]
    assert summary["readings"]["count"] == 0
    assert summary["data_integrity"]["not_measured"] == ["blood_pressure", "temperature"]


def test_audit_log_records_reads_and_device_writes(client, db, physio, admin):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    device_post(client, key, heart_rate=80, spo2=97)
    client.get(f"/api/v1/patients/{patient['id']}", headers=physio)

    log = client.get("/api/v1/audit-log", headers=admin)
    assert log.status_code == 200
    actions = [row["action"] for row in log.json()["items"]]
    assert "patient.created" in actions
    assert "reading.created" in actions
    assert "patient.read" in actions
    device_rows = [row for row in log.json()["items"] if row["action"] == "reading.created"]
    assert device_rows[0]["actor_type"] == "device"
    assert device_rows[0]["actor_device_id"]


def test_audit_log_is_admin_only(client, physio):
    assert client.get("/api/v1/audit-log", headers=physio).status_code == 403


def test_rejected_write_leaves_no_audit_row(client, db, physio):
    patient = create_patient(client, physio)
    before = db.execute(
        "SELECT count(*) AS n FROM audit_log WHERE action = 'reading.created'"
    ).fetchone()["n"]
    client.post(
        f"/api/v1/patients/{patient['id']}/readings", headers=physio, json={"temperature_c": 37.0}
    )
    after = db.execute(
        "SELECT count(*) AS n FROM audit_log WHERE action = 'reading.created'"
    ).fetchone()["n"]
    assert before == after


def test_change_and_audit_commit_or_roll_back_together(client, db):
    """The audit row is written in the request's transaction, not beside it."""
    from app.db import get_pool
    from app.services.audit import audit

    with pytest.raises(RuntimeError):
        with get_pool().connection() as conn:
            conn.execute(
                """INSERT INTO users (email, password_hash, full_name, role)
                   VALUES ('rollback@test.local', 'x', 'Rollback', 'admin')"""
            )
            audit(conn, action="test.rolled_back")
            raise RuntimeError("boom")

    assert db.execute(
        "SELECT count(*) AS n FROM users WHERE email = 'rollback@test.local'"
    ).fetchone()["n"] == 0
    assert db.execute(
        "SELECT count(*) AS n FROM audit_log WHERE action = 'test.rolled_back'"
    ).fetchone()["n"] == 0


# --------------------------------------------------------------- completions

def complete(client, headers, reading_id, **payload):
    body = {"systolic_bp": 128, "diastolic_bp": 82, "temperature_c": 36.9,
            "temperature_source": "external_thermometer", **payload}
    return client.post(f"/api/v1/readings/{reading_id}/completion", headers=headers, json=body)


def test_completion_fills_blood_pressure_and_temperature_without_rewriting_the_reading(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    created = device_post(client, key, heart_rate=78.0, spo2=97.0, finger_detected=True).json()
    reading_id = created["reading_id"]

    response = complete(client, physio, reading_id)
    assert response.status_code == 201, response.text
    reading = response.json()["reading"]
    assert reading["systolic_bp"] == 128
    assert reading["diastolic_bp"] == 82
    assert reading["temperature_c"] == 36.9
    assert reading["completion"]["systolic_bp"] == 128
    assert set(reading["values_completed_by_hand"]) == {"systolic_bp", "diastolic_bp", "temperature_c"}
    assert "blood_pressure_not_measured" not in reading["quality_flags"]
    assert "values_completed_by_hand" in reading["quality_flags"]

    stored = db.execute("SELECT systolic_bp, temperature_c FROM readings WHERE id = %s", (reading_id,)).fetchone()
    assert stored["systolic_bp"] is None
    assert stored["temperature_c"] is None


def test_a_second_completion_is_refused(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    reading_id = device_post(client, key, heart_rate=78.0, spo2=97.0, finger_detected=True).json()["reading_id"]
    assert complete(client, physio, reading_id).status_code == 201
    second = complete(client, physio, reading_id, systolic_bp=130)
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "conflict"


def test_completion_needs_a_temperature_source(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    reading_id = device_post(client, key, heart_rate=78.0, spo2=97.0, finger_detected=True).json()["reading_id"]
    response = client.post(
        f"/api/v1/readings/{reading_id}/completion",
        headers=physio,
        json={"systolic_bp": 128, "diastolic_bp": 82, "temperature_c": 36.9},
    )
    assert response.status_code == 422


def test_completed_reading_lets_the_model_run(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    reading_id = device_post(client, key, heart_rate=78.0, spo2=97.0, finger_detected=True).json()["reading_id"]
    before = client.post(f"/api/v1/readings/{reading_id}/predict", headers=physio)
    assert before.json()["model"]["available"] is False
    complete(client, physio, reading_id)
    after = client.post(f"/api/v1/readings/{reading_id}/predict", headers=physio)
    assert after.json()["model"]["available"] is True


# --------------------------------------------------------------- agent runs

def agent_run(client, headers, patient_id, **extra):
    response = client.post(f"/api/v1/patients/{patient_id}/agent/runs", headers=headers, json=extra)
    assert response.status_code == 201, response.text
    return response.json()


def test_agent_run_records_its_steps_and_drafts_proposals(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    device_post(client, key, heart_rate=78.0, spo2=97.0, finger_detected=True)

    run = agent_run(client, physio, patient["id"])
    assert run["status"] == "completed"
    tools = [step["tool"] for step in run["steps"]]
    assert tools[:4] == ["patient_profile", "readings_history", "sessions_history", "threshold_rules"]
    assert "compare_history" in tools
    assert run["findings"]
    kinds = {proposal["kind"] for proposal in run["proposals"]}
    assert {"session_plan", "report_draft"} <= kinds
    assert all(proposal["status"] == "pending" for proposal in run["proposals"])


def test_agent_without_readings_proposes_a_reading_and_does_not_invent_one(client, physio):
    patient = create_patient(client, physio)
    run = agent_run(client, physio, patient["id"])
    assert run["findings"][0]["code"] == "no_recent_data"
    assert run["metrics"]["readings_reviewed"] == 0
    assert run["metrics"]["model"]["available"] is False


def test_completing_a_reading_runs_the_agent(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    reading_id = device_post(client, key, heart_rate=78.0, spo2=97.0, finger_detected=True).json()["reading_id"]
    body = complete(client, physio, reading_id).json()
    assert body["agent_run"]["trigger"] == "reading_completed"
    assert body["agent_run"]["metrics"]["model"]["available"] is True


def test_closing_a_session_runs_the_agent(client, db, physio):
    patient = create_patient(client, physio)
    session = client.post("/api/v1/sessions", headers=physio, json={"patient_id": patient["id"], "exercise": "knee"}).json()
    closed = client.patch(
        f"/api/v1/sessions/{session['id']}",
        headers=physio,
        json={"ended_at": "2026-12-25T10:00:00Z", "reps": 22, "pain_score": 3},
    )
    assert closed.status_code == 200, closed.text
    assert closed.json()["agent_run"]["trigger"] == "session_close"
    listed = client.get(f"/api/v1/patients/{patient['id']}/agent/runs", headers=physio).json()
    assert listed["count"] == 1


def test_approving_a_report_draft_generates_the_report(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    device_post(client, key, heart_rate=78.0, spo2=97.0, finger_detected=True)
    run = agent_run(client, physio, patient["id"])
    draft = next(proposal for proposal in run["proposals"] if proposal["kind"] == "report_draft")

    approved = client.post(f"/api/v1/agent/proposals/{draft['id']}/approve", headers=physio)
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["status"] == "approved"
    assert body["report_id"]
    report = client.get(f"/api/v1/reports/{body['report_id']}", headers=physio)
    assert report.status_code == 200
    assert report.json()["summary"]["model_output_included"] is False

    again = client.post(f"/api/v1/agent/proposals/{draft['id']}/approve", headers=physio)
    assert again.status_code == 409


def test_dismissing_a_proposal_keeps_the_decision(client, physio):
    patient = create_patient(client, physio)
    run = agent_run(client, physio, patient["id"])
    proposal = run["proposals"][0]
    dismissed = client.post(f"/api/v1/agent/proposals/{proposal['id']}/dismiss", headers=physio)
    assert dismissed.status_code == 200
    assert dismissed.json()["status"] == "dismissed"


def test_patient_role_cannot_run_the_agent(client, db, physio, patient_user):
    own = create_patient(client, physio, "Own Patient", user_id=str(patient_user["id"]))
    token = login(client, "patient@test.local", "Patient12345!")
    assert client.post(f"/api/v1/patients/{own['id']}/agent/runs", headers=auth(token), json={}).status_code == 403


# ------------------------------------------------------- report model appendix

def test_report_includes_the_model_appendix_only_when_asked(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    reading_id = device_post(client, key, heart_rate=78.0, spo2=97.0, finger_detected=True).json()["reading_id"]
    complete(client, physio, reading_id)

    plain = client.post("/api/v1/reports", headers=physio, json={"patient_id": patient["id"]}).json()
    assert plain["summary"]["model_output_included"] is False
    assert plain["summary"]["model_appendix"] is None

    with_model = client.post(
        "/api/v1/reports", headers=physio,
        json={"patient_id": patient["id"], "include_model_output": True},
    ).json()
    appendix = with_model["summary"]["model_appendix"]
    assert with_model["summary"]["model_output_included"] is True
    assert appendix["included"] is True
    assert appendix["scored_readings"] == 1
    assert appendix["items"][0]["label"]
    assert "not a diagnosis" in appendix["note"].lower()


def test_report_counts_a_completed_reading_as_measured(client, db, physio):
    patient = create_patient(client, physio)
    key = create_device(db, patient["id"])
    reading_id = device_post(client, key, heart_rate=78.0, spo2=97.0, finger_detected=True).json()["reading_id"]
    complete(client, physio, reading_id)
    report = client.post("/api/v1/reports", headers=physio, json={"patient_id": patient["id"]}).json()
    coverage = report["summary"]["readings"]["measurement_coverage"]
    assert coverage["blood_pressure"] == 1.0
    assert coverage["temperature"] == 1.0
