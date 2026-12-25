"""The rehabilitation agent.

What it is, stated plainly because the rest of the app is held to the same rule:
a deterministic agent loop, not a language model. It runs a fixed sequence of
tools over the patient's stored record, writes down every step, and turns what it
finds into proposals. The served Random Forest is one of its tools, and its output
is reported as a label match to synthetic training data, never as a diagnosis.

Nothing it proposes is applied by itself. Every proposal is a draft that waits for
a clinician: approving a report draft creates the report, approving a follow-up or
a session plan marks it accepted, and dismissing it keeps the decision on the record.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from psycopg import Connection
from psycopg.types.json import Jsonb

from app.constants import MODEL_DISCLAIMER
from app.domain.readings import merge_completion, serialize_reading
from app.domain.triage import compute_triage
from app.errors import conflict, not_found
from app.services.access import get_patient_or_404
from app.services.audit import audit
from app.services.model_boundary import model_status
from app.services.reading_completions import load_for, serialize_many
from app.services.reports import jsonable

HISTORY_DAYS = 14
HISTORY_LIMIT = 30
BASELINE_EXCLUDED = 1  # the latest reading is compared against the ones before it

TRIGGER_LABELS = {
    "manual": "Run from the app",
    "session_close": "Rehabilitation session closed",
    "reading_completed": "Reading completed by hand",
    "scheduled": "Scheduled run",
}


# --------------------------------------------------------------------- helpers

def _step(steps: list[dict[str, Any]], tool: str, title: str, detail: str, data: Optional[dict[str, Any]] = None, status: str = "ok") -> None:
    steps.append({"tool": tool, "title": title, "detail": detail, "status": status, "data": data or {}})


def _finding(code: str, severity: str, title: str, detail: str, evidence: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return {"code": code, "severity": severity, "title": title, "detail": detail, "evidence": evidence or {}}


def _mean(values: list[float]) -> Optional[float]:
    if not values:
        return None
    return round(sum(values) / len(values), 1)


def _fmt(value: Optional[float], unit: str = "") -> str:
    if value is None:
        return "not measured"
    text = f"{value:.1f}" if isinstance(value, float) else str(value)
    return f"{text} {unit}".strip()


# ----------------------------------------------------------------------- tools

def _tool_patient(conn: Connection, patient: dict[str, Any], steps: list[dict[str, Any]]) -> dict[str, Any]:
    age = None
    if patient.get("date_of_birth"):
        born = patient["date_of_birth"]
        today = datetime.now(timezone.utc).date()
        age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    profile = {
        "full_name": patient["full_name"],
        "age": age,
        "sex": patient.get("sex"),
        "primary_condition": patient.get("primary_condition"),
        "height_cm": float(patient["height_cm"]) if patient.get("height_cm") is not None else None,
        "weight_kg": float(patient["weight_kg"]) if patient.get("weight_kg") is not None else None,
    }
    detail = f"{profile['full_name']}"
    if age is not None:
        detail += f", {age} years"
    detail += f". Condition: {profile['primary_condition'] or 'not recorded'}."
    _step(steps, "patient_profile", "Read the patient record", detail, profile)
    return profile


def _tool_readings(conn: Connection, patient_id: str, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    since = datetime.now(timezone.utc) - timedelta(days=HISTORY_DAYS)
    with conn.cursor() as cur:
        cur.execute(
            """SELECT * FROM readings
               WHERE patient_id = %s AND recorded_at >= %s
               ORDER BY recorded_at DESC LIMIT %s""",
            (patient_id, since, HISTORY_LIMIT),
        )
        rows = cur.fetchall()
    readings = serialize_many(conn, rows)
    if not readings:
        _step(
            steps,
            "readings_history",
            "Read the stored readings",
            f"No reading in the last {HISTORY_DAYS} days.",
            {"count": 0, "window_days": HISTORY_DAYS},
            status="skipped",
        )
        return []
    measured = sum(1 for row in readings if row["systolic_bp"] is not None and row["temperature_c"] is not None)
    _step(
        steps,
        "readings_history",
        "Read the stored readings",
        f"{len(readings)} reading(s) in the last {HISTORY_DAYS} days; {measured} carry blood pressure and temperature.",
        {
            "count": len(readings),
            "window_days": HISTORY_DAYS,
            "complete": measured,
            "latest_at": readings[0]["recorded_at"],
        },
    )
    return readings


def _tool_sessions(conn: Connection, patient_id: str, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """SELECT * FROM sessions WHERE patient_id = %s
               ORDER BY started_at DESC LIMIT 5""",
            (patient_id,),
        )
        rows = cur.fetchall()
    sessions = [
        {
            "id": str(row["id"]),
            "started_at": row["started_at"],
            "ended_at": row["ended_at"],
            "exercise": row["exercise"],
            "reps": row["reps"],
            "pain_score": float(row["pain_score"]) if row.get("pain_score") is not None else None,
            "notes": row["notes"],
        }
        for row in rows
    ]
    if not sessions:
        _step(steps, "sessions_history", "Read the rehabilitation sessions", "No session recorded yet.", {"count": 0}, status="skipped")
        return []
    last = sessions[0]
    _step(
        steps,
        "sessions_history",
        "Read the rehabilitation sessions",
        f"{len(sessions)} session(s); the last one was {last['exercise'] or 'unspecified'} with "
        f"{last['reps'] if last['reps'] is not None else 'no'} reps and pain "
        f"{_fmt(last['pain_score'], '/ 10')}.",
        {"count": len(sessions), "last": last},
    )
    return sessions


def _tool_triage(latest: dict[str, Any], steps: list[dict[str, Any]]) -> dict[str, Any]:
    triage = latest["triage"]
    flags = triage["flags"]
    detail = (
        f"{len(flags)} threshold flag(s): " + ", ".join(flag["code"] for flag in flags)
        if flags
        else "No threshold flag on the latest reading."
    )
    _step(steps, "threshold_rules", "Apply the threshold rules", detail, {"flags": flags, "not_measured": triage["not_measured"]})
    return triage


def _tool_model(latest: dict[str, Any], steps: list[dict[str, Any]]) -> dict[str, Any]:
    model = model_status(latest)
    if model.get("available"):
        _step(
            steps,
            "served_model",
            "Ask the served Random Forest",
            f"Label {model['label']} with probability {round(model['confidence'] * 100, 1)}%. "
            "A match to synthetic training data, not a diagnosis.",
            {"label": model["label"], "confidence": model["confidence"], "version": model.get("version")},
        )
    else:
        _step(
            steps,
            "served_model",
            "Ask the served Random Forest",
            f"Skipped: {model.get('reason')}. Missing {', '.join(model.get('missing_features') or []) or 'nothing'}.",
            {"reason": model.get("reason"), "missing_features": model.get("missing_features")},
            status="skipped",
        )
    return model


def _tool_history(readings: list[dict[str, Any]], steps: list[dict[str, Any]]) -> dict[str, Any]:
    if len(readings) < 2:
        _step(steps, "compare_history", "Compare with the patient's earlier readings", "Nothing to compare against yet.", {}, status="skipped")
        return {}
    latest = readings[0]
    previous = readings[BASELINE_EXCLUDED:]
    baseline = {
        "heart_rate": _mean([r["heart_rate"] for r in previous if r["heart_rate"] is not None]),
        "spo2": _mean([r["spo2"] for r in previous if r["spo2"] is not None]),
        "systolic_bp": _mean([r["systolic_bp"] for r in previous if r["systolic_bp"] is not None]),
        "temperature_c": _mean([r["temperature_c"] for r in previous if r["temperature_c"] is not None]),
    }
    change = {
        "heart_rate": round(latest["heart_rate"] - baseline["heart_rate"], 1)
        if latest["heart_rate"] is not None and baseline["heart_rate"] is not None
        else None,
        "spo2": round(latest["spo2"] - baseline["spo2"], 1)
        if latest["spo2"] is not None and baseline["spo2"] is not None
        else None,
        "systolic_bp": round(latest["systolic_bp"] - baseline["systolic_bp"], 1)
        if latest["systolic_bp"] is not None and baseline["systolic_bp"] is not None
        else None,
        "temperature_c": round(latest["temperature_c"] - baseline["temperature_c"], 1)
        if latest["temperature_c"] is not None and baseline["temperature_c"] is not None
        else None,
    }
    detail = (
        f"Compared with {len(previous)} earlier reading(s): heart rate {_fmt(change['heart_rate'], 'bpm')}, "
        f"SpO2 {_fmt(change['spo2'], 'points')}, systolic {_fmt(change['systolic_bp'], 'mmHg')}, "
        f"temperature {_fmt(change['temperature_c'], 'C')}."
    )
    _step(steps, "compare_history", "Compare with the patient's earlier readings", detail, {"baseline": baseline, "change": change})
    return {"baseline": baseline, "change": change}


# ------------------------------------------------------------------- decisions

def _decide(
    *,
    patient: dict[str, Any],
    readings: list[dict[str, Any]],
    sessions: list[dict[str, Any]],
    triage: Optional[dict[str, Any]],
    model: Optional[dict[str, Any]],
    history: dict[str, Any],
    steps: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str, str]:
    findings: list[dict[str, Any]] = []
    proposals: list[dict[str, Any]] = []

    if not readings:
        findings.append(
            _finding(
                "no_recent_data",
                "info",
                "No recent readings",
                f"No reading has been recorded for this patient in the last {HISTORY_DAYS} days, so there is nothing to review.",
            )
        )
        proposals.append(
            {
                "kind": "follow_up",
                "title": "Take a fresh reading",
                "body": "Record at least one reading with the device (heart rate and SpO2) and complete it with a cuff reading and a thermometer, then run the agent again.",
                "payload": {"reason": "no_recent_data"},
            }
        )
        summary = "No readings in the review window; nothing was reviewed and one follow-up was proposed."
        _step(steps, "decide", "Decide what to propose", "Nothing to review; proposed a fresh reading.", {"findings": 1, "proposals": 1})
        return findings, proposals, "info", summary

    latest = readings[0]

    for flag in triage["flags"] if triage else []:
        severity = "urgent" if flag["severity"] == "critical" else "attention"
        findings.append(
            _finding(
                f"flag_{flag['code']}",
                severity,
                flag["code"].replace("_", " ").capitalize(),
                flag["message"],
                {"value": flag.get("value"), "unit": flag.get("unit"), "reading_id": latest["id"]},
            )
        )

    if latest["values_completed_by_hand"]:
        findings.append(
            _finding(
                "completed_by_hand",
                "info",
                "Reading completed by hand",
                "Blood pressure and/or temperature on the latest reading were entered by a clinician, not measured by the device.",
                {"fields": latest["values_completed_by_hand"]},
            )
        )
    elif latest["systolic_bp"] is None or latest["temperature_c"] is None:
        missing = [name for name, value in (("blood pressure", latest["systolic_bp"]), ("temperature", latest["temperature_c"])) if value is None]
        findings.append(
            _finding(
                "incomplete_reading",
                "info",
                "Reading is incomplete",
                f"The latest reading has no {' or '.join(missing)}. The served model needs both, so it cannot score this reading until they are entered.",
                {"missing": missing, "reading_id": latest["id"]},
            )
        )
        proposals.append(
            {
                "kind": "complete_reading",
                "title": "Complete the latest reading",
                "body": f"Add the {' and '.join(missing)} from a cuff or a thermometer to the reading at {latest['recorded_at']}. The reading stays as the device sent it; the entered values are stored beside it.",
                "payload": {"reading_id": latest["id"], "missing": missing},
            }
        )

    if model and model.get("available"):
        findings.append(
            _finding(
                "model_output",
                "info",
                f"Model label: {model['label']}",
                f"The served Random Forest returned {model['label']} at {round(model['confidence'] * 100, 1)}% probability. "
                "That is a match to the synthetic training data it learned, not a finding about the patient.",
                {"label": model["label"], "confidence": model["confidence"], "version": model.get("version")},
            )
        )

    change = history.get("change") or {}
    if change.get("heart_rate") is not None and abs(change["heart_rate"]) >= 10:
        findings.append(
            _finding(
                "heart_rate_change",
                "attention",
                "Heart rate moved from the patient's baseline",
                f"Heart rate changed by {change['heart_rate']:+.1f} bpm against the mean of the earlier readings.",
                {"change": change["heart_rate"]},
            )
        )
    if change.get("spo2") is not None and change["spo2"] <= -3:
        findings.append(
            _finding(
                "spo2_drop",
                "attention",
                "SpO2 below the patient's baseline",
                f"SpO2 fell {abs(change['spo2']):.1f} points against the mean of the earlier readings.",
                {"change": change["spo2"]},
            )
        )
    if change.get("systolic_bp") is not None and abs(change["systolic_bp"]) >= 10:
        findings.append(
            _finding(
                "blood_pressure_change",
                "attention",
                "Blood pressure moved from the patient's baseline",
                f"Systolic pressure changed by {change['systolic_bp']:+.1f} mmHg against the earlier readings.",
                {"change": change["systolic_bp"]},
            )
        )

    if sessions:
        last = sessions[0]
        if last["pain_score"] is not None and last["pain_score"] >= 6:
            findings.append(
                _finding(
                    "high_pain_session",
                    "attention",
                    "High pain score in the last session",
                    f"The last session ({last['exercise'] or 'unspecified exercise'}) was recorded at {last['pain_score']} / 10.",
                    {"session_id": last["id"], "pain_score": last["pain_score"]},
                )
            )
        started = last["started_at"]
        if started and started < datetime.now(timezone.utc) - timedelta(days=7):
            findings.append(
                _finding(
                    "session_gap",
                    "info",
                    "No session in the last week",
                    f"The last rehabilitation session started on {started.date().isoformat()}.",
                    {"session_id": last["id"]},
                )
            )
    else:
        findings.append(
            _finding("no_sessions", "info", "No rehabilitation session yet", "No session has been recorded for this patient.", {})
        )

    attention = [f for f in findings if f["severity"] in ("attention", "urgent")]
    if attention:
        top = "urgent" if any(f["severity"] == "urgent" for f in attention) else "attention"
        headline = attention[0]
        proposals.append(
            {
                "kind": "follow_up",
                "title": f"Follow up: {headline['title'].lower()}",
                "body": f"{headline['detail']} Suggested follow-up: review this patient before the next session and repeat the measurement that moved.",
                "payload": {"findings": [f["code"] for f in attention]},
            }
        )
        alert_level = top
    else:
        alert_level = "info"

    last_reps = sessions[0]["reps"] if sessions and sessions[0]["reps"] is not None else None
    exercise = (sessions[0]["exercise"] if sessions else None) or patient.get("primary_condition") or "supervised exercise"
    target = (last_reps + 5) if last_reps is not None else 20
    proposals.append(
        {
            "kind": "session_plan",
            "title": "Draft next session",
            "body": f"{exercise}: {target} repetitions, pain kept under 5 / 10, stop on strong face tension or a shoulder tilt above 8 degrees.",
            "payload": {"exercise": exercise, "target_reps": target, "basis": "last session" if last_reps is not None else "default"},
        }
    )
    proposals.append(
        {
            "kind": "report_draft",
            "title": "Draft a 7-day report",
            "body": "Approve to generate the period report for the last 7 days from the stored readings. The report lists measured values and threshold flags only; the model output stays out unless it is asked for.",
            "payload": {"period_days": 7},
        }
    )

    summary = (
        f"Reviewed {len(readings)} reading(s) and {len(sessions)} session(s). "
        f"{len(findings)} finding(s), {len(proposals)} draft(s) waiting for a clinician."
    )
    _step(
        steps,
        "decide",
        "Decide what to propose",
        summary,
        {"findings": [f["code"] for f in findings], "proposals": [p["kind"] for p in proposals], "alert_level": alert_level},
    )
    return findings, proposals, alert_level, summary


# ------------------------------------------------------------------------ run

def run_agent(
    conn: Connection,
    *,
    patient_id: str,
    trigger: str = "manual",
    session_id: Optional[str] = None,
    user: Optional[dict[str, Any]] = None,
    ip: Optional[str] = None,
) -> dict[str, Any]:
    patient = get_patient_or_404(conn, patient_id)
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO agent_runs (patient_id, session_id, trigger, status, created_by)
               VALUES (%s, %s, %s, 'running', %s) RETURNING *""",
            (patient["id"], session_id, trigger, user["id"] if user else None),
        )
        run = cur.fetchone()

    steps: list[dict[str, Any]] = []
    try:
        profile = _tool_patient(conn, patient, steps)
        readings = _tool_readings(conn, str(patient["id"]), steps)
        sessions = _tool_sessions(conn, str(patient["id"]), steps)
        latest = readings[0] if readings else None
        triage = _tool_triage(latest, steps) if latest else None
        model = _tool_model(latest, steps) if latest else None
        history = _tool_history(readings, steps) if readings else {}
        findings, proposals, alert_level, summary = _decide(
            patient=patient,
            readings=readings,
            sessions=sessions,
            triage=triage,
            model=model,
            history=history,
            steps=steps,
        )
    except Exception as error:  # a failed run is recorded, never silently dropped
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE agent_runs SET status = 'failed', error = %s, finished_at = now() WHERE id = %s",
                (f"{type(error).__name__}: {error}", run["id"]),
            )
        raise

    for position, step in enumerate(steps):
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO agent_steps (run_id, position, tool, title, detail, status, data)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (run["id"], position, step["tool"], step["title"], step["detail"], step["status"], Jsonb(jsonable(step["data"]))),
            )

    for proposal in proposals:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO agent_proposals (run_id, patient_id, kind, title, body, payload)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (
                    run["id"],
                    patient["id"],
                    proposal["kind"],
                    proposal["title"],
                    proposal["body"],
                    Jsonb(jsonable(proposal["payload"])),
                ),
            )

    metrics = {
        "readings_reviewed": len(readings),
        "sessions_reviewed": len(sessions),
        "history": history,
        "profile": profile,
        "model": {
            "available": bool(model and model.get("available")),
            "label": (model or {}).get("label"),
            "confidence": (model or {}).get("confidence"),
            "reason": (model or {}).get("reason"),
        },
        "model_disclaimer": MODEL_DISCLAIMER,
    }

    with conn.cursor() as cur:
        cur.execute(
            """UPDATE agent_runs
               SET status = 'completed', alert_level = %s, summary = %s, findings = %s,
                   metrics = %s, finished_at = now()
               WHERE id = %s RETURNING *""",
            (alert_level, summary, Jsonb(jsonable(findings)), Jsonb(jsonable(metrics)), run["id"]),
        )
        run = cur.fetchone()

    audit(
        conn,
        action="agent.run.completed",
        actor_type="system" if user is None else "user",
        actor_user_id=str(user["id"]) if user else None,
        entity_type="agent_run",
        entity_id=str(run["id"]),
        metadata={
            "patient_id": str(patient["id"]),
            "trigger": trigger,
            "alert_level": alert_level,
            "findings": len(findings),
            "proposals": len(proposals),
        },
        ip=ip,
    )
    return run_json(conn, run)


# ---------------------------------------------------------------------- shapes

def proposal_json(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "run_id": str(row["run_id"]),
        "patient_id": str(row["patient_id"]),
        "kind": row["kind"],
        "title": row["title"],
        "body": row["body"],
        "payload": row["payload"],
        "status": row["status"],
        "report_id": str(row["report_id"]) if row.get("report_id") else None,
        "decided_at": row["decided_at"],
        "created_at": row["created_at"],
    }


def run_json(conn: Connection, run: dict[str, Any], include_steps: bool = True) -> dict[str, Any]:
    payload = {
        "id": str(run["id"]),
        "patient_id": str(run["patient_id"]),
        "session_id": str(run["session_id"]) if run.get("session_id") else None,
        "trigger": run["trigger"],
        "trigger_label": TRIGGER_LABELS.get(run["trigger"], run["trigger"]),
        "status": run["status"],
        "alert_level": run.get("alert_level"),
        "summary": run.get("summary"),
        "findings": run.get("findings") or [],
        "metrics": run.get("metrics") or {},
        "error": run.get("error"),
        "created_at": run["created_at"],
        "finished_at": run.get("finished_at"),
    }
    if include_steps:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM agent_steps WHERE run_id = %s ORDER BY position", (run["id"],))
            steps = cur.fetchall()
            cur.execute("SELECT * FROM agent_proposals WHERE run_id = %s ORDER BY created_at", (run["id"],))
            proposals = cur.fetchall()
        payload["steps"] = [
            {
                "id": str(step["id"]),
                "position": step["position"],
                "tool": step["tool"],
                "title": step["title"],
                "detail": step["detail"],
                "status": step["status"],
                "data": step["data"],
            }
            for step in steps
        ]
        payload["proposals"] = [proposal_json(row) for row in proposals]
    return payload


def get_run(conn: Connection, run_id: str) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM agent_runs WHERE id = %s", (run_id,))
        run = cur.fetchone()
    if run is None:
        raise not_found("Agent run not found")
    return run


def decide(
    conn: Connection,
    *,
    proposal_id: str,
    decision: str,
    user: dict[str, Any],
    ip: Optional[str] = None,
) -> dict[str, Any]:
    """Approve or dismiss a proposal. Approving a report draft generates the report."""
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM agent_proposals WHERE id = %s", (proposal_id,))
        proposal = cur.fetchone()
    if proposal is None:
        raise not_found("Proposal not found")
    if proposal["status"] != "pending":
        raise conflict(f"This proposal is already {proposal['status']}")

    report_id = proposal.get("report_id")
    if decision == "approve" and proposal["kind"] == "report_draft":
        from app.services.reports import create_report

        days = int((proposal.get("payload") or {}).get("period_days") or 7)
        run = get_run(conn, str(proposal["run_id"]))
        period_end = datetime.now(timezone.utc)
        period_start = period_end - timedelta(days=days)
        report = create_report(
            conn,
            patient_id=str(proposal["patient_id"]),
            session_id=str(run["session_id"]) if run.get("session_id") else None,
            period_start=period_start,
            period_end=period_end,
            notes=f"Generated from the rehabilitation agent run {str(run['id'])[:8]} and approved by a clinician.",
            user=user,
            ip=ip,
        )
        report_id = report["id"]

    with conn.cursor() as cur:
        cur.execute(
            """UPDATE agent_proposals
               SET status = %s, decided_by = %s, decided_at = now(), report_id = %s
               WHERE id = %s RETURNING *""",
            ("approved" if decision == "approve" else "dismissed", user["id"], report_id, proposal["id"]),
        )
        row = cur.fetchone()

    audit(
        conn,
        action=f"agent.proposal.{'approved' if decision == 'approve' else 'dismissed'}",
        actor_user_id=str(user["id"]),
        entity_type="agent_proposal",
        entity_id=str(proposal["id"]),
        metadata={
            "patient_id": str(proposal["patient_id"]),
            "kind": proposal["kind"],
            "run_id": str(proposal["run_id"]),
            "report_id": str(report_id) if report_id else None,
        },
        ip=ip,
    )
    return proposal_json(row)
