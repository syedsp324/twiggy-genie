"""Password hashing (scrypt, stdlib) and bearer tokens (random, stored hashed)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import ApiToken, User


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=64)
    return f"{salt.hex()}${key.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, key_hex = stored.split("$")
        want = bytes.fromhex(key_hex)
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=16384, r=8, p=1, dklen=64)
    except ValueError:
        return False
    return hmac.compare_digest(got, want)


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def issue_token(db: Session, user_id: str, kind: str) -> str:
    """Create a bearer token. The raw token is returned once; only its hash is stored."""
    raw = "tg_" + secrets.token_urlsafe(32)
    db.add(ApiToken(user_id=user_id, token_hash=_hash_token(raw), kind=kind))
    db.flush()
    return raw


def user_for_token(db: Session, raw: str | None) -> User | None:
    if not raw or not raw.startswith("tg_"):
        return None
    row = db.execute(
        select(User)
        .join(ApiToken, ApiToken.user_id == User.id)
        .where(ApiToken.token_hash == _hash_token(raw), ApiToken.revoked_at.is_(None))
    ).scalar_one_or_none()
    return row


def revoke_token(db: Session, raw: str) -> None:
    tok = db.execute(select(ApiToken).where(ApiToken.token_hash == _hash_token(raw))).scalar_one_or_none()
    if tok:
        tok.revoked_at = datetime.now(timezone.utc).replace(tzinfo=None)
