"""The connection to PostgreSQL: one engine for the process, one session per request."""

from __future__ import annotations

from collections.abc import Iterator
from functools import cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.settings import get_settings


def sqlalchemy_url(url: str) -> str:
    """postgresql://... names no driver; SQLAlchemy should use psycopg 3."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


@cache
def engine() -> Engine:
    settings = get_settings()
    return create_engine(
        sqlalchemy_url(settings.database_url),
        pool_size=4, max_overflow=0, pool_pre_ping=True,
        pool_timeout=settings.pool_timeout_seconds,    # wait this long for a free connection, then fail
        connect_args={"connect_timeout": 5},
    )


@cache
def _sessions() -> sessionmaker[Session]:
    return sessionmaker(engine(), expire_on_commit=False)


def new_session() -> Session:
    return _sessions()()


def get_session() -> Iterator[Session]:
    """FastAPI dependency: a session for one request, closed when the response is sent."""
    with new_session() as session:
        yield session
