"""Get the database ready before the web app starts. Run by the migrate service in docker-compose.yml.

    python -m app.migrate

1. As the owner role (MIGRATION_DATABASE_URL): run the migrations to the latest one.
2. As the owner: make sure the app's role (the user in DATABASE_URL) exists with its password,
   can read and write rows, cannot create, alter or drop anything, and has a statement timeout.
   This works on a database that already exists, unlike the postgres image's init scripts.
3. As the app role: load the checked studies.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import psycopg
from alembic import command
from alembic.config import Config
from psycopg import sql

from app.settings import get_settings

log = logging.getLogger("reserves.migrate")
ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"


def owner_url() -> str:
    settings = get_settings()
    if not settings.migration_database_url:
        raise SystemExit("MIGRATION_DATABASE_URL is not set: the migrations need the role that owns the tables.")
    return settings.migration_database_url


def upgrade() -> None:
    command.upgrade(Config(str(ALEMBIC_INI)), "head")


def ensure_app_role(owner: str, app: str, statement_timeout_ms: int) -> str:
    """Create or update the app's role from the user and password in its URL. Returns the role name."""
    parts = urlsplit(app)
    role, password, database = unquote(parts.username or ""), unquote(parts.password or ""), parts.path.lstrip("/")
    if not role or not password:
        raise SystemExit("DATABASE_URL must name the app's role and its password.")
    owner_role = unquote(urlsplit(owner).username or "")
    if role == owner_role:
        raise SystemExit("DATABASE_URL must use a different role from MIGRATION_DATABASE_URL.")

    name, owner_name = sql.Identifier(role), sql.Identifier(owner_role)
    with psycopg.connect(owner, autocommit=True) as conn:
        exists = conn.execute("select 1 from pg_roles where rolname = %s", (role,)).fetchone()
        if not exists:
            conn.execute(sql.SQL("create role {}").format(name))
        conn.execute(sql.SQL(
            "alter role {} with login nosuperuser nocreatedb nocreaterole noinherit noreplication nobypassrls "
            "password {}"
        ).format(name, sql.Literal(password)))
        conn.execute(sql.SQL("alter role {} set statement_timeout = {}").format(
            name, sql.Literal(f"{statement_timeout_ms}ms")))
        conn.execute(sql.SQL("alter role {} set idle_in_transaction_session_timeout = '60s'").format(name))
        conn.execute(sql.SQL("grant connect on database {} to {}").format(sql.Identifier(database), name))
        conn.execute(sql.SQL("revoke create on schema public from public, {}").format(name))
        conn.execute(sql.SQL("grant usage on schema public to {}").format(name))
        conn.execute(sql.SQL("grant select, insert, update, delete on all tables in schema public to {}").format(name))
        conn.execute(sql.SQL("revoke insert, update, delete on alembic_version from {}").format(name))
        conn.execute(sql.SQL("grant usage, select on all sequences in schema public to {}").format(name))
        conn.execute(sql.SQL(
            "alter default privileges for role {} in schema public grant select, insert, update, delete on tables to {}"
        ).format(owner_name, name))
        conn.execute(sql.SQL(
            "alter default privileges for role {} in schema public grant usage, select on sequences to {}"
        ).format(owner_name, name))
    return role


def main() -> int:
    settings = get_settings()
    upgrade()
    # Alembic sets up logging from alembic.ini; set it again for this module's own lines.
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", force=True)
    role = ensure_app_role(owner_url(), settings.database_url, settings.statement_timeout_ms)
    log.info("App role %s is ready", role)

    from app.db import new_session
    from app.load import load_checked

    with new_session() as session:
        counts = load_checked(session)
    log.info("Checked studies: %s", ", ".join(f"{n} {what}" for what, n in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
