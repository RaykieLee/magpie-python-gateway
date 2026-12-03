from __future__ import annotations

import os
from pathlib import Path
from cryptography.fernet import Fernet


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("MAGPIE_DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "magpie_gateway.db"
DATABASE_URL = os.environ.get("MAGPIE_DATABASE_URL", f"sqlite:///{DB_PATH}")

KEY_FILE = DATA_DIR / ".master.key"


def load_or_create_master_key() -> bytes:
    env_key = os.environ.get("MAGPIE_MASTER_KEY")
    if env_key:
        return env_key.encode("utf-8")
    if KEY_FILE.exists():
        return KEY_FILE.read_bytes().strip()
    key = Fernet.generate_key()
    KEY_FILE.write_bytes(key)
    try:
        os.chmod(KEY_FILE, 0o600)
    except OSError:
        pass
    return key


MASTER_KEY = load_or_create_master_key()
CORS_ORIGINS = os.environ.get(
    "MAGPIE_CORS_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000,http://localhost:4173",
).split(",")
