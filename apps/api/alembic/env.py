"""Alembic environment: reads the database URL from RankSEO settings."""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool

from rankseo import models  # noqa: F401 - registers all tables on Base.metadata
from rankseo.config import get_settings
from rankseo.db import Base, get_engine

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _url() -> str:
    return get_settings().database_url


def render_item(type_, obj, autogen_context):
    """Render RankSEO's UTCDateTime as a plain timezone-aware DateTime.

    Migrations must not depend on application code, so the custom TypeDecorator
    is emitted as its underlying ``sa.DateTime(timezone=True)``.
    """
    from rankseo.db import UTCDateTime

    if type_ == "type" and isinstance(obj, UTCDateTime):
        return "sa.DateTime(timezone=True)"
    return False


def run_migrations_offline() -> None:
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        render_item=render_item,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = get_engine()
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            render_item=render_item,
            # Batch mode lets SQLite handle ALTER operations in later migrations.
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()


