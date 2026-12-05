"""The connection to PostgreSQL: one engine for the process, one session per request."""

from __future__ import annotations

import os
from collections.abc import Iterator
from functools import cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

DEFAULT_URL = "postgresql://spend:spend@127.0.0.1:5432/spend"


def database_url() -> str:
    return sqlalchemy_url(os.environ.get("DATABASE_URL", DEFAULT_URL))


def sqlalchemy_url(url: str) -> str:
    """postgresql://... names no driver; SQLAlchemy should use psycopg 3."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


@cache
def engine() -> Engine:
    return create_engine(database_url(), pool_size=4, max_overflow=0, pool_pre_ping=True)


@cache
def _sessions() -> sessionmaker[Session]:
    return sessionmaker(engine(), expire_on_commit=False)


def new_session() -> Session:
    return _sessions()()


def get_session() -> Iterator[Session]:
    """FastAPI dependency: a session for one request, closed when the response is sent."""
    with new_session() as session:
        yield session
