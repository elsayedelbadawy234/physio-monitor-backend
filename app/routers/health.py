from fastapi import APIRouter, Depends
from psycopg import Connection

from app.db import get_conn
from app.services import model_boundary

router = APIRouter(tags=["health"])


@router.get("/health")
def health(conn: Connection = Depends(get_conn)):
    database = "up"
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
    except Exception:
        database = "down"
    model = model_boundary.status()
    return {
        "status": "ok" if database == "up" else "degraded",
        "database": database,
        "model_service": "served_model_output" if model["loaded"] else "unavailable",
        "model": {
            "name": model["name"],
            "version": model["version"],
            "loaded": model["loaded"],
            "trees": model.get("trees"),
        },
        "version": "0.1.0",
    }
