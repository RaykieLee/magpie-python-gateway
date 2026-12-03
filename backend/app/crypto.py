from __future__ import annotations

import hashlib
import hmac
import secrets
from cryptography.fernet import Fernet, InvalidToken

from .config import MASTER_KEY

_fernet = Fernet(MASTER_KEY)


def encrypt_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    return _fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(ciphertext: str) -> str:
    if not ciphertext:
        return ""
    try:
        return _fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        return ""


def mask_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    if len(plaintext) <= 6:
        return "***"
    if len(plaintext) <= 10:
        return f"{plaintext[:2]}***{plaintext[-2:]}"
    return f"{plaintext[:4]}***{plaintext[-4:]}"


def generate_api_key() -> tuple[str, str, str]:
    """Return (raw_key, prefix, sha256_hash)."""
    token = secrets.token_urlsafe(24)
    raw_key = f"mp_{token}"
    prefix = raw_key[:11]
    key_hash = hash_api_key(raw_key)
    return raw_key, prefix, key_hash


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def hmac_placeholder_token(
    salt: str,
    scope: str,
    category: str,
    original_value: str,
) -> str:
    """Generate a deterministic, tenant/session-scoped non-guessable placeholder."""
    key = hashlib.sha256(f"{salt}:{scope}".encode("utf-8")).digest()
    digest = hmac.new(key, f"{category}:{original_value}".encode("utf-8"), hashlib.sha256).hexdigest()[:10]
    safe_cat = "".join(c for c in category.upper() if c.isalnum() or c == "_") or "PII"
    return f"__MP_{safe_cat}_{digest}__"
