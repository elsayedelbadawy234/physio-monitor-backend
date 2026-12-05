from typing import Optional

from fastapi import APIRouter, Depends, Query
from psycopg import Connection

from app.db import get_conn
from app.deps import require_roles

router = APIRouter(prefix="/audit-log", tags=["audit"])


@router.get("")
def list_audit_log(
    limit: int = Query(100, ge=1, le=500),
    action: Optional[str] = Query(None, max_length=100),
    entity_type: Optional[str] = Query(None, max_length=100),
    entity_id: Optional[str] = Query(None, max_length=100),
    _: dict = Depends(require_roles("admin")),
    conn: Connection = Depends(get_conn),
):
    where, params = [], []
    if action:
        where.append("action = %s")
        params.append(action)
    if entity_type:
        where.append("entity_type = %s")
        params.append(entity_type)
    if entity_id:
        where.append("entity_id = %s")
        params.append(entity_id)
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT id, actor_type, actor_user_id, actor_device_id, action, entity_type,
                       entity_id, metadata, ip, created_at
                FROM audit_log {where_sql} ORDER BY created_at DESC LIMIT %s""",
            params + [limit],
        )
        rows = cur.fetchall()
    return {
        "items": [
            {
                "id": row["id"],
                "actor_type": row["actor_type"],
                "actor_user_id": str(row["actor_user_id"]) if row["actor_user_id"] else None,
                "actor_device_id": str(row["actor_device_id"]) if row["actor_device_id"] else None,
                "action": row["action"],
                "entity_type": row["entity_type"],
                "entity_id": row["entity_id"],
                "metadata": row["metadata"],
                "ip": row["ip"],
                "created_at": row["created_at"],
            }
            for row in rows
        ],
        "count": len(rows),
    }
