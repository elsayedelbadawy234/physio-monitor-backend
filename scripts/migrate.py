"""Apply every .sql file in migrations/ in filename order, once each.

Usage:
    python -m scripts.migrate
    DATABASE_URL=postgresql://... python -m scripts.migrate
"""
import sys
from pathlib import Path

from psycopg import connect
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import config  # noqa: E402


def run(database_url: str | None = None) -> int:
    url = database_url or config.database_url
    applied_count = 0
    with connect(url, row_factory=dict_row) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS schema_migrations (
                 version text PRIMARY KEY,
                 applied_at timestamptz NOT NULL DEFAULT now()
               )"""
        )
        applied = {row["version"] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
        files = sorted(config.migrations_dir.glob("*.sql"))
        for path in files:
            if path.name in applied:
                continue
            with conn.transaction():
                conn.execute(path.read_text())
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (path.name,))
            applied_count += 1
            print(f"applied {path.name}")
    print(f"{applied_count} migration(s) applied, {len(files)} file(s) present")
    return applied_count


if __name__ == "__main__":
    run()
