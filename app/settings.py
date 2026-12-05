"""Every setting the app reads, in one place, from environment variables.

Checked when the app starts: a missing required one stops it with a clear message.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    # The app's own PostgreSQL role: it can read and write rows, and change nothing else.
    database_url: str = Field(description="postgresql://<app role>:<password>@<host>:5432/<database>")
    # The role that owns the tables. Only the migrations use it; the web app never receives it.
    migration_database_url: str | None = None

    # Only needed for visitor uploads. Without it the upload box is switched off.
    anthropic_api_key: SecretStr | None = None
    anthropic_timeout_seconds: float = 600   # one read of a long study takes a few minutes at most
    try_daily_limit: int = Field(15, ge=0)   # each upload costs about $0.25 to $1 to read
    try_time_limit_seconds: int = Field(600, gt=0)   # an upload not finished by then is stopped

    statement_timeout_ms: int = Field(15_000, gt=0)   # for the app role, set by app/migrate.py
    pool_timeout_seconds: float = 10

    repo_url: str = ""
    hosted_on: str = ""                      # "oracle" on the live server
    data_dir: Path = ROOT / "data" / "verified"
    upload_dir: Path = ROOT / "data" / "uploads"
    log_level: str = "INFO"

    @field_validator("anthropic_api_key")
    @classmethod
    def empty_key_is_no_key(cls, value: SecretStr | None) -> SecretStr | None:
        return value if value and value.get_secret_value() else None

    @field_validator("hosted_on")
    @classmethod
    def lower(cls, value: str) -> str:
        return value.lower()


class SettingsError(RuntimeError):
    pass


@cache
def get_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']).upper()}: {'missing' if e['type'] == 'missing' else e['msg']}"
            for e in error.errors()
        )
        raise SettingsError(f"Settings are not valid. {problems}. See .env.example.") from None
