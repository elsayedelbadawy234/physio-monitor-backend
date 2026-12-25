from fastapi import APIRouter, Depends, Query, Request
from psycopg import Connection

from app.db import get_conn
from app.deps import client_ip, require_roles
from app.errors import not_found
from app.schemas import AgentRunIn
from app.services.access import get_patient_for_user
from app.services.agent import decide, get_run, run_agent, run_json

router = APIRouter(tags=["agent"])


@router.post("/patients/{patient_id}/agent/runs", status_code=201)
def start_run(
    patient_id: str,
    payload: AgentRunIn,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio")),
    conn: Connection = Depends(get_conn),
):
    """Run the rehabilitation agent over the patient's stored record.

    Every tool it calls is written down with the run, and everything medical it
    proposes comes back as a draft that waits for a clinician.
    """
    patient = get_patient_for_user(conn, patient_id, user)
    return run_agent(
        conn,
        patient_id=str(patient["id"]),
        trigger="manual",
        session_id=payload.session_id,
        user=user,
        ip=client_ip(request),
    )


@router.get("/patients/{patient_id}/agent/runs")
def list_runs(
    patient_id: str,
    limit: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_roles("admin", "physio", "patient")),
    conn: Connection = Depends(get_conn),
):
    patient = get_patient_for_user(conn, patient_id, user)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM agent_runs WHERE patient_id = %s ORDER BY created_at DESC LIMIT %s",
            (patient["id"], limit),
        )
        rows = cur.fetchall()
    return {"items": [run_json(conn, row, include_steps=True) for row in rows], "count": len(rows)}


@router.get("/agent/runs/{run_id}")
def read_run(
    run_id: str,
    user: dict = Depends(require_roles("admin", "physio", "patient")),
    conn: Connection = Depends(get_conn),
):
    run = get_run(conn, run_id)
    get_patient_for_user(conn, str(run["patient_id"]), user)
    return run_json(conn, run)


@router.post("/agent/proposals/{proposal_id}/approve")
def approve_proposal(
    proposal_id: str,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio")),
    conn: Connection = Depends(get_conn),
):
    proposal = _proposal_for_user(conn, proposal_id, user)
    return decide(conn, proposal_id=str(proposal["id"]), decision="approve", user=user, ip=client_ip(request))


@router.post("/agent/proposals/{proposal_id}/dismiss")
def dismiss_proposal(
    proposal_id: str,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio")),
    conn: Connection = Depends(get_conn),
):
    proposal = _proposal_for_user(conn, proposal_id, user)
    return decide(conn, proposal_id=str(proposal["id"]), decision="dismiss", user=user, ip=client_ip(request))


def _proposal_for_user(conn: Connection, proposal_id: str, user: dict) -> dict:
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM agent_proposals WHERE id = %s", (proposal_id,))
        proposal = cur.fetchone()
    if proposal is None:
        raise not_found("Proposal not found")
    get_patient_for_user(conn, str(proposal["patient_id"]), user)
    return proposal
