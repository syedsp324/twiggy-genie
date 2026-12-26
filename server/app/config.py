"""Environment configuration."""

from __future__ import annotations

import os
from pathlib import Path

def _load_dotenv() -> None:
    """Read KEY=VALUE lines from server/.env into the environment (real env vars win). .env is git-ignored."""
    path = Path(__file__).resolve().parent.parent / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()

IS_PROD = os.getenv("APP_ENV", "dev") == "prod"


def _secret(name: str, dev_default: str) -> str:
    value = os.getenv(name)
    if value:
        return value
    if IS_PROD:
        raise RuntimeError(f"{name} must be set when APP_ENV=prod")
    return dev_default


def _db_url() -> str:
    url = os.getenv("DATABASE_URL", "sqlite:///./twiggy.db")
    # Neon gives postgresql://...; SQLAlchemy needs the psycopg driver name.
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


DATABASE_URL = _db_url()
DATA_DIR = Path(os.getenv("DATA_DIR", str(Path(__file__).resolve().parent.parent / "data")))
CONFIRMATION_SECRET = _secret("CONFIRMATION_SECRET", "dev-only-confirmation-secret")

# Order simulator: simulated minutes per real minute. 10 means a 40 minute delivery takes 4 real minutes.
SIM_SPEED = float(os.getenv("SIM_SPEED", "10"))

# Average courier speed used for the travel part of the ETA.
TRAVEL_MINUTES_PER_KM = float(os.getenv("TRAVEL_MINUTES_PER_KM", "2.0"))

# Only for the evaluation ablation: return raw restaurant descriptions (including injected text).
EXPOSE_RAW_DESCRIPTIONS = os.getenv("EXPOSE_RAW_DESCRIPTIONS", "") == "1"
# Only for the evaluation ablation: turn the Safety Kernel checks off. Never set in production.
DISABLE_KERNEL = os.getenv("DISABLE_KERNEL", "") == "1" and not IS_PROD
