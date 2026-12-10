"""Shared request dependencies."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from ..db import session_scope


def get_session() -> Iterator[Session]:
    """One database session per request, committed when the request succeeds."""
    with session_scope() as s:
        yield s


SessionDep = Annotated[Session, Depends(get_session)]
