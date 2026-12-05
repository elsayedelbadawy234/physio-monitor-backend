import os
import sys
from pathlib import Path

import pytest
from psycopg import connect
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://postgres@127.0.0.1:55432/physio_test"
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("JWT_SECRET", "test-only-secret")
os.environ.setdefault("ENV", "test")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.security import hash_password  # noqa: E402
from scripts.migrate import run  # noqa: E402

TRUNCATE = """TRUNCATE audit_log, predictions, reports, sessions, readings, devices, patients, users
             RESTART IDENTITY CASCADE"""


@pytest.fixture(scope="session", autouse=True)
def migrated():
    run(TEST_DATABASE_URL)


@pytest.fixture()
def db():
    with connect(TEST_DATABASE_URL, row_factory=dict_row) as conn:
        yield conn


@pytest.fixture(autouse=True)
def clean(db):
    db.execute(TRUNCATE)
    db.commit()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def make_user(db, email: str, password: str, role: str, full_name: str = "Test User") -> dict:
    return db.execute(
        """INSERT INTO users (email, password_hash, full_name, role)
           VALUES (%s, %s, %s, %s) RETURNING *""",
        (email, hash_password(password), full_name, role),
    ).fetchone()


def login(client, email: str, password: str) -> str:
    response = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["token"]


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def admin(client, db):
    make_user(db, "admin@test.local", "Admin12345!", "admin", "Admin")
    db.commit()
    return auth(login(client, "admin@test.local", "Admin12345!"))


@pytest.fixture()
def physio(client, db):
    make_user(db, "physio@test.local", "Physio12345!", "physio", "Physio")
    db.commit()
    return auth(login(client, "physio@test.local", "Physio12345!"))


@pytest.fixture()
def patient_user(client, db):
    user = make_user(db, "patient@test.local", "Patient12345!", "patient", "Patient")
    db.commit()
    return user
