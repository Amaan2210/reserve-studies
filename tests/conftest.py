"""The tests get their own database, built by the migrations, so they never touch the working one.

TEST_DATABASE_URL names it (default: spend_test on the local server). It is dropped and
made again at the start of each run. Tests that need it are skipped when PostgreSQL is not running.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

FIXTURES = Path(__file__).parent / "fixtures"
TEST_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://spend:spend@127.0.0.1:5432/spend_test")
TEST_DB = TEST_URL.rsplit("/", 1)[1]
assert TEST_DB.endswith("_test"), "the tests drop their database; its name must end in _test"

# Set before any app module is imported: they read these when imported.
os.environ["DATABASE_URL"] = TEST_URL
os.environ["DATA_DIR"] = str(FIXTURES)
os.environ["UPLOAD_DIR"] = tempfile.mkdtemp(prefix="reserves-test-uploads-")


@pytest.fixture(scope="session")
def database() -> str:
    """A fresh, empty database at the latest migration."""
    server = TEST_URL.rsplit("/", 1)[0] + "/postgres"
    try:
        admin = psycopg.connect(server, autocommit=True, connect_timeout=2)
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL is not running")
    with admin:
        admin.execute(sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(TEST_DB)))
        admin.execute(sql.SQL("create database {}").format(sql.Identifier(TEST_DB)))

    from alembic import command
    from alembic.config import Config

    command.upgrade(Config(str(Path(__file__).parent.parent / "alembic.ini")), "head")
    return TEST_URL


@pytest.fixture(scope="session")
def client(database):
    """The website, with the made-up study in tests/fixtures loaded."""
    from fastapi.testclient import TestClient

    from app.db import new_session
    from app.load import load_checked
    from app.main import app

    with new_session() as session:
        load_checked(session)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db(database):
    from app.db import new_session

    with new_session() as session:
        yield session
