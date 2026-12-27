from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from fastapi import Header, HTTPException

from app.db import session_scope
from app.models import User
from app.security import parse_bearer, user_from_token


def current_user_id(authorization: str | None = Header(default=None)) -> int:
    token = parse_bearer(authorization)
    with session_scope() as db:
        user = user_from_token(db, token)
        if user is None:
            raise HTTPException(status_code=401, detail="Missing or invalid bearer token",
                                headers={"WWW-Authenticate": "Bearer"})
        return user.id


@contextmanager
def user_db(user_id: int) -> Iterator[tuple]:
    """One transaction scoped to the authenticated user. Commits before the route returns."""
    with session_scope() as db:
        user = db.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=401, detail="User no longer exists")
        yield db, user
