"""Runs the migrations against DATABASE_URL."""

from logging.config import fileConfig

from alembic import context

from app.db import database_url, engine
from app.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def include_object(obj, name, type_, reflected, compare_to):
    """The views are made by hand in the migrations; autogenerate must not treat them as tables."""
    return not (type_ == "table" and obj.info.get("is_view"))


def run_offline() -> None:
    context.configure(url=database_url(), target_metadata=Base.metadata, include_object=include_object,
                      literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    with engine().connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata, include_object=include_object)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_offline()
else:
    run_online()
