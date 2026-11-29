from __future__ import annotations

import base64
import hashlib
import logging
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings

logger = logging.getLogger(__name__)


def _derive_fernet_key(raw: str) -> bytes:
    """Accept a url-safe Fernet key, or hash any secret into one."""
    raw = (raw or "").strip()
    if not raw:
        raw = "dev-insecure-fernet-key-change-me"
        logger.warning("FERNET_KEY missing; using insecure development key")
    try:
        key = raw.encode("ascii")
        Fernet(key)  # validate
        return key
    except Exception:
        digest = hashlib.sha256(raw.encode("utf-8")).digest()
        return base64.urlsafe_b64encode(digest)


@lru_cache
def get_fernet() -> Fernet:
    return Fernet(_derive_fernet_key(get_settings().fernet_key))


def encrypt_text(plain: str) -> str:
    if plain == "":
        return ""
    if plain.startswith("enc:"):
        return plain
    token = get_fernet().encrypt(plain.encode("utf-8")).decode("ascii")
    return f"enc:{token}"


def decrypt_text(stored: str) -> str:
    if not stored:
        return ""
    if not stored.startswith("enc:"):
        return stored
    try:
        return get_fernet().decrypt(stored[4:].encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Failed to decrypt credential payload") from exc


def decrypt_lines(stored: str | None) -> list[str]:
    if not stored:
        return []
    return [ln for ln in decrypt_text(stored).splitlines() if ln.strip()]
