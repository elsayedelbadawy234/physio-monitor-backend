"""Provision a device and print its key once.

Usage:
    python -m scripts.create_device --device-id esp32-physio-01 --patient-id <uuid>
The key is printed and stored only as a sha256 hash; if it is lost, create a new one.
"""
import argparse
import secrets
import sys
from pathlib import Path

from psycopg import connect
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import config  # noqa: E402
from app.security import hash_device_key  # noqa: E402


def create_device(conn, device_id: str, patient_id: str | None, label: str | None) -> str:
    key = f"dev_{secrets.token_urlsafe(24)}"
    conn.execute(
        """INSERT INTO devices (device_id, label, patient_id, api_key_hash, api_key_prefix)
           VALUES (%s, %s, %s, %s, %s)""",
        (device_id, label, patient_id, hash_device_key(key), key[:8]),
    )
    return key


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--device-id", required=True)
    parser.add_argument("--patient-id", default=None)
    parser.add_argument("--label", default=None)
    args = parser.parse_args()

    with connect(config.database_url, row_factory=dict_row) as conn:
        key = create_device(conn, args.device_id, args.patient_id, args.label)
    print(f"device_id: {args.device_id}")
    print(f"X-Device-Key: {key}")
    print("Store this key on the device now: only its hash is kept.")


if __name__ == "__main__":
    main()
