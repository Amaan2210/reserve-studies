"""The tests get their own database, built by the migrations, so they never touch the working one.

TEST_DATABASE_URL names it (default: spend_test on the local server). It is dropped and
made again at the start of each run. Tests that need it are skipped when PostgreSQL is not running.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from psycopg import sql

FIXTURES = Path(__file__).parent / "fixtures"
# The role that owns the test database: it makes it, and runs the migrations.
# Same server and owner as docker-compose.yml; run `uv run --env-file .env pytest` to pass its password.
OWNER_URL = os.environ.get(
    "TEST_DATABASE_URL", f"postgresql://spend:{os.environ.get('POSTGRES_PASSWORD', 'spend')}@127.0.0.1:5432/spend_test"
)
TEST_DB = OWNER_URL.rsplit("/", 1)[1]
assert TEST_DB.endswith("_test"), "the tests drop their database; its name must end in _test"
# The app runs as its own restricted role, as it does in production.
_owner = urlsplit(OWNER_URL)
APP_URL = urlunsplit(_owner._replace(netloc=f"reserves_app_test:app-test-password@{_owner.hostname}:{_owner.port}"))

# Set before the settings are first read.
os.environ.update({
    "DATABASE_URL": APP_URL,
    "MIGRATION_DATABASE_URL": OWNER_URL,
    "DATA_DIR": str(FIXTURES),
    "UPLOAD_DIR": tempfile.mkdtemp(prefix="reserves-test-uploads-"),
    "ANTHROPIC_API_KEY": "",           # never the real key: no test may reach the AI service
    "TRY_DAILY_LIMIT": "10",
    "REPO_URL": "",
    "HOSTED_ON": "",
})


@pytest.fixture(scope="session")
def database() -> str:
    """A fresh database at the latest migration, with the app's role set up."""
    server = OWNER_URL.rsplit("/", 1)[0] + "/postgres"
    try:
        admin = psycopg.connect(server, autocommit=True, connect_timeout=2)
    except psycopg.OperationalError as error:
        if "authentication failed" in str(error):
            raise              # running but refusing us: a wrong password must fail, not skip
        pytest.skip("PostgreSQL is not running")
    with admin:
        admin.execute(sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(TEST_DB)))
        admin.execute(sql.SQL("create database {}").format(sql.Identifier(TEST_DB)))

    from app.migrate import ensure_app_role, upgrade

    upgrade()
    ensure_app_role(OWNER_URL, APP_URL, statement_timeout_ms=15_000)
    return APP_URL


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


@pytest.fixture
def uploads_on(monkeypatch):
    """Uploads switched on, with a key that is never sent anywhere."""
    from pydantic import SecretStr

    from app.settings import get_settings

    monkeypatch.setattr(get_settings(), "anthropic_api_key", SecretStr("test-key-not-used"))
