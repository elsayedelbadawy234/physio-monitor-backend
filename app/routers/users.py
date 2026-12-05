from fastapi import APIRouter, Depends, Request
from psycopg import Connection

from app.db import get_conn
from app.deps import client_ip, require_roles, user_json
from app.errors import conflict, not_found
from app.schemas import UserCreateIn, UserUpdateIn
from app.security import hash_password
from app.services.audit import audit

router = APIRouter(prefix="/users", tags=["users"])


@router.get("")
def list_users(conn: Connection = Depends(get_conn), _: dict = Depends(require_roles("admin"))):
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM users ORDER BY created_at ASC")
        rows = cur.fetchall()
    return {"items": [user_json(row) for row in rows], "count": len(rows)}


@router.post("", status_code=201)
def create_user(
    payload: UserCreateIn,
    request: Request,
    conn: Connection = Depends(get_conn),
    admin: dict = Depends(require_roles("admin")),
):
    try:
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO users (email, password_hash, full_name, role)
                   VALUES (%s, %s, %s, %s) RETURNING *""",
                (payload.email.lower(), hash_password(payload.password), payload.full_name, payload.role),
            )
            row = cur.fetchone()
    except Exception as exc:  # unique violation on email
        if getattr(exc, "sqlstate", None) == "23505":
            raise conflict("A user with that email already exists")
        raise
    audit(
        conn,
        action="user.created",
        actor_user_id=str(admin["id"]),
        entity_type="user",
        entity_id=str(row["id"]),
        metadata={"role": payload.role},
        ip=client_ip(request),
    )
    return user_json(row)


@router.patch("/{user_id}")
def update_user(
    user_id: str,
    payload: UserUpdateIn,
    request: Request,
    conn: Connection = Depends(get_conn),
    admin: dict = Depends(require_roles("admin")),
):
    sets, params = [], []
    for field in ("full_name", "role", "is_active"):
        value = getattr(payload, field)
        if value is not None:
            sets.append(f"{field} = %s")
            params.append(value)
    if payload.password is not None:
        sets.append("password_hash = %s")
        params.append(hash_password(payload.password))
    if not sets:
        raise conflict("Nothing to update")
    params.append(user_id)
    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE users SET {', '.join(sets)}, updated_at = now() WHERE id = %s RETURNING *",
            params,
        )
        row = cur.fetchone()
    if row is None:
        raise not_found("User not found")
    audit(
        conn,
        action="user.updated",
        actor_user_id=str(admin["id"]),
        entity_type="user",
        entity_id=str(user_id),
        metadata={"fields": sorted(payload.model_fields_set)},
        ip=client_ip(request),
    )
    return user_json(row)
