from fastapi import APIRouter, Depends, Request
from psycopg import Connection

from app.config import config
from app.db import get_conn
from app.deps import client_ip, get_current_user, user_json
from app.errors import bad_request, conflict, unauthorized
from app.schemas import ChangePasswordIn, LoginIn, RegisterIn
from app.security import create_token, hash_password, verify_password
from app.services.audit import audit

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login")
def login(payload: LoginIn, request: Request, conn: Connection = Depends(get_conn)):
    email = payload.email.lower()
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM users WHERE email = %s AND is_active = true", (email,))
        user = cur.fetchone()

    if user is None or not verify_password(payload.password, user["password_hash"]):
        audit(conn, action="auth.login_failed", metadata={"email": email}, ip=client_ip(request))
        raise unauthorized("Wrong email or password")

    audit(
        conn,
        action="auth.login",
        actor_user_id=str(user["id"]),
        entity_type="user",
        entity_id=str(user["id"]),
        ip=client_ip(request),
    )
    return {
        "token": create_token(user),
        "expires_in_minutes": config.jwt_expires_minutes,
        "user": user_json(user),
    }


@router.post("/register", status_code=201)
def register(payload: RegisterIn, request: Request, conn: Connection = Depends(get_conn)):
    """Create a clinician account from the register page and sign them in.

    The role is always `physio`: a public form must not be able to mint an
    admin. Duplicate emails are rejected with 409 rather than a silent login.
    """
    email = payload.email.lower()
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE email = %s", (email,))
        if cur.fetchone() is not None:
            raise conflict("An account with this email already exists. Sign in instead.")
        cur.execute(
            """INSERT INTO users (email, password_hash, full_name, role)
                   VALUES (%s, %s, %s, 'physio')
                   RETURNING *""",
            (email, hash_password(payload.password), payload.full_name.strip()),
        )
        user = cur.fetchone()

    audit(
        conn,
        action="auth.register",
        actor_user_id=str(user["id"]),
        entity_type="user",
        entity_id=str(user["id"]),
        ip=client_ip(request),
    )
    return {
        "token": create_token(user),
        "expires_in_minutes": config.jwt_expires_minutes,
        "user": user_json(user),
    }


@router.get("/me")
def me(user: dict = Depends(get_current_user)):
    return user_json(user)


@router.post("/change-password")
def change_password(
    payload: ChangePasswordIn,
    request: Request,
    user: dict = Depends(get_current_user),
    conn: Connection = Depends(get_conn),
):
    if not verify_password(payload.current_password, user["password_hash"]):
        raise bad_request("Current password is wrong")
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE users SET password_hash = %s, updated_at = now() WHERE id = %s",
            (hash_password(payload.new_password), user["id"]),
        )
    audit(
        conn,
        action="auth.password_changed",
        actor_user_id=str(user["id"]),
        entity_type="user",
        entity_id=str(user["id"]),
        ip=client_ip(request),
    )
    return {"ok": True}
