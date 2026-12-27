"""Password hashing and opaque bearer tokens (stdlib only, no extra deps)."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.config import settings
from app.models import AuthToken, User

_PBKDF2_ROUNDS = 240_000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), _PBKDF2_ROUNDS).hex()
    return f"pbkdf2_sha256${_PBKDF2_ROUNDS}${salt}${digest}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        _, rounds, salt, digest = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(rounds)).hex()
        return hmac.compare_digest(calc, digest)
    except ValueError:
        return False


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def issue_token(db: Session, user: User, label: str = "login") -> str:
    raw = "tw_" + secrets.token_urlsafe(32)
    db.add(AuthToken(
        token_hash=_hash_token(raw), user_id=user.id, label=label,
        expires_at=clock.now() + timedelta(days=settings.TOKEN_TTL_DAYS),
    ))
    db.flush()
    return raw


def user_from_token(db: Session, raw: str | None) -> User | None:
    if not raw:
        return None
    row = db.scalar(select(AuthToken).where(AuthToken.token_hash == _hash_token(raw.strip())))
    if row is None:
        return None
    if row.expires_at is not None and clock.as_utc(row.expires_at) < clock.now():
        return None
    return db.get(User, row.user_id)


def parse_bearer(header_value: str | None) -> str | None:
    if not header_value:
        return None
    parts = header_value.strip().split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
        return parts[1].strip()
    return None
