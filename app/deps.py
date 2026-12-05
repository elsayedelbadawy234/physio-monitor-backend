"""Request dependencies: the current user, role gates, pagination, JSON shapes."""
from datetime import datetime
from typing import Any, Optional

import jwt
from fastapi import Depends, Query, Request
from psycopg import Connection

from app.db import get_conn
from app.errors import forbidden, unauthorized
from app.security import decode_token


def client_ip(request: Request) -> Optional[str]:
    return request.client.host if request.client else None


def get_current_user(request: Request, conn: Connection = Depends(get_conn)) -> dict[str, Any]:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise unauthorized("Send an Authorization: Bearer <token> header")
    try:
        payload = decode_token(header[7:].strip())
    except jwt.PyJWTError:
        raise unauthorized("Token is invalid or expired")
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM users WHERE id = %s AND is_active = true", (payload.get("sub"),))
        user = cur.fetchone()
    if user is None:
        raise unauthorized("Account is not active")
    return user


def require_roles(*roles: str):
    def dependency(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        if user["role"] not in roles:
            raise forbidden(f"Requires role: {' or '.join(roles)}")
        return user

    return dependency


def pagination(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    from_: Optional[datetime] = Query(None, alias="from"),
    to: Optional[datetime] = Query(None),
) -> dict[str, Any]:
    return {"limit": limit, "offset": offset, "from": from_, "to": to}


def user_json(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(user["id"]),
        "email": user["email"],
        "full_name": user["full_name"],
        "role": user["role"],
        "is_active": user["is_active"],
        "created_at": user["created_at"],
    }


def patient_json(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "user_id": str(row["user_id"]) if row.get("user_id") else None,
        "full_name": row["full_name"],
        "date_of_birth": row["date_of_birth"],
        "sex": row["sex"],
        "height_cm": float(row["height_cm"]) if row.get("height_cm") is not None else None,
        "weight_kg": float(row["weight_kg"]) if row.get("weight_kg") is not None else None,
        "primary_condition": row["primary_condition"],
        "notes": row["notes"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "archived_at": row["archived_at"],
    }


def session_json(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "patient_id": str(row["patient_id"]),
        "therapist_id": str(row["therapist_id"]) if row.get("therapist_id") else None,
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "exercise": row["exercise"],
        "reps": row["reps"],
        "pain_score": float(row["pain_score"]) if row.get("pain_score") is not None else None,
        "notes": row["notes"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
