from fastapi import APIRouter, Depends
from psycopg import Connection

from app.db import get_conn

router = APIRouter(tags=["health"])


@router.get("/health")
def health(conn: Connection = Depends(get_conn)):
    database = "up"
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
    except Exception:
        database = "down"
    return {
        "status": "ok" if database == "up" else "degraded",
        "database": database,
        "model_service": "not_served_in_v1",
        "version": "0.1.0",
    }
