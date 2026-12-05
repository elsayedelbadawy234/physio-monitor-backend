"""PostgreSQL access. No ORM: the schema is small and the SQL is the documentation."""
from contextlib import contextmanager
from typing import Optional

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import config

_pool: Optional[ConnectionPool] = None


def open_pool() -> None:
    """Create the pool once per process (a closed psycopg pool cannot be reopened)."""
    global _pool
    if _pool is not None:
        return
    _pool = ConnectionPool(
        conninfo=config.database_url,
        min_size=1,
        max_size=10,
        kwargs={"row_factory": dict_row},
        open=False,
    )
    _pool.open()
    _pool.wait(timeout=10)


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def get_pool() -> ConnectionPool:
    if _pool is None:
        raise RuntimeError("database pool is not open")
    return _pool


def get_conn():
    """FastAPI dependency: one connection and one transaction per request.

    The connection context manager commits on a clean exit and rolls back on an
    exception, which is what makes "the audit row commits with the change" true.
    """
    with get_pool().connection() as conn:
        yield conn


@contextmanager
def transaction():
    """For scripts and services that are not inside a request."""
    with get_pool().connection() as conn:
        yield conn
