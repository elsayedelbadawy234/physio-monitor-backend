"""Configuration read once at import time from the environment (.env is loaded first)."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


class Config:
    env: str = os.getenv("ENV", "development")
    database_url: str = os.getenv(
        "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:5432/physio_monitor"
    )
    jwt_secret: str = os.getenv("JWT_SECRET", "")
    jwt_expires_minutes: int = int(os.getenv("JWT_EXPIRES_MINUTES", "720"))
    port: int = int(os.getenv("PORT", "4000"))
    bcrypt_rounds: int = int(os.getenv("BCRYPT_ROUNDS", "10"))
    device_rate_limit_per_minute: int = int(os.getenv("DEVICE_RATE_LIMIT_PER_MINUTE", "120"))
    cors_origins: list = [
        origin.strip()
        for origin in os.getenv("CORS_ORIGINS", "http://localhost:5173").split(",")
        if origin.strip()
    ]
    migrations_dir: Path = BASE_DIR / "migrations"

    def validate(self) -> None:
        if not self.jwt_secret:
            if self.env == "production":
                raise RuntimeError("JWT_SECRET must be set when ENV=production")
            # Loud on purpose: a development default must never reach a deployment.
            self.jwt_secret = "dev-only-insecure-secret-change-me"
            print("[config] JWT_SECRET not set - using the insecure development default")


config = Config()
config.validate()
