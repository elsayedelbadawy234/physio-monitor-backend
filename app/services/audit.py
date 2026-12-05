"""Append-only audit trail. Call inside the same transaction as the change it describes."""
from typing import Any, Optional

from psycopg import Connection
from psycopg.types.json import Jsonb


def audit(
    conn: Connection,
    *,
    action: str,
    actor_type: str = "user",
    actor_user_id: Optional[str] = None,
    actor_device_id: Optional[str] = None,
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
    ip: Optional[str] = None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO audit_log
                (actor_type, actor_user_id, actor_device_id, action, entity_type, entity_id, metadata, ip)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                actor_type,
                actor_user_id,
                actor_device_id,
                action,
                entity_type,
                str(entity_id) if entity_id is not None else None,
                Jsonb(metadata or {}),
                ip,
            ),
        )
