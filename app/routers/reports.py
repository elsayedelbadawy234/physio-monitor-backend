from fastapi import APIRouter, Depends, Request
from psycopg import Connection

from app.db import get_conn
from app.deps import client_ip, pagination, require_roles
from app.errors import not_found
from app.schemas import ReportCreateIn
from app.services.access import get_patient_for_user
from app.services.reports import create_report, report_json

router = APIRouter(tags=["reports"])


@router.post("/reports", status_code=201)
def generate_report(
    payload: ReportCreateIn,
    request: Request,
    user: dict = Depends(require_roles("admin", "physio")),
    conn: Connection = Depends(get_conn),
):
    row = create_report(
        conn,
        patient_id=payload.patient_id,
        session_id=payload.session_id,
        period_start=payload.period_start,
        period_end=payload.period_end,
        notes=payload.notes,
        user=user,
        ip=client_ip(request),
        include_model_output=payload.include_model_output,
    )
    return report_json(row)


@router.get("/reports/{report_id}")
def read_report(
    report_id: str,
    user: dict = Depends(require_roles("admin", "physio", "patient")),
    conn: Connection = Depends(get_conn),
):
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM reports WHERE id = %s", (report_id,))
        row = cur.fetchone()
    if row is None:
        raise not_found("Report not found")
    get_patient_for_user(conn, str(row["patient_id"]), user)
    return report_json(row)


@router.get("/patients/{patient_id}/reports")
def list_patient_reports(
    patient_id: str,
    page: dict = Depends(pagination),
    user: dict = Depends(require_roles("admin", "physio", "patient")),
    conn: Connection = Depends(get_conn),
):
    patient = get_patient_for_user(conn, patient_id, user)
    with conn.cursor() as cur:
        cur.execute(
            """SELECT id, patient_id, session_id, generated_by, generated_at,
                      period_start, period_end, format
               FROM reports WHERE patient_id = %s ORDER BY generated_at DESC LIMIT %s OFFSET %s""",
            (patient["id"], page["limit"], page["offset"]),
        )
        rows = cur.fetchall()
    return {
        "items": [report_json(row, include_summary=False) for row in rows],
        "count": len(rows),
        "limit": page["limit"],
        "offset": page["offset"],
    }
