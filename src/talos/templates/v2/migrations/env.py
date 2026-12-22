"""由 AppSettings 驱动的 Alembic 数据库迁移环境。"""

from __future__ import annotations

from alembic import context
from sqlalchemy import Connection, Engine, create_engine, pool
from sqlalchemy.exc import OperationalError

from infrastructure.config import get_settings
from infrastructure.database.bootstrap import (
    create_database_if_missing,
    is_missing_database_error,
)

config = context.config

if config.config_file_name is not None:
    from logging.config import fileConfig

    fileConfig(config.config_file_name)

target_metadata = None


def _to_sqlalchemy_url(url: str) -> str:
    """将 psycopg URL 转为 SQLAlchemy 2.x 的 postgresql+psycopg 方言。"""
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    return url


def run_migrations_offline() -> None:
    url = _to_sqlalchemy_url(get_settings().resolved_database_url)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _open_migration_connection(raw_url: str) -> tuple[Engine, Connection]:
    """连接目标数据库；若目标库不存在则自动建库并重试一次。"""
    sa_url = _to_sqlalchemy_url(raw_url)
    engine = create_engine(sa_url, poolclass=pool.NullPool)
    try:
        return engine, engine.connect()
    except OperationalError as exc:
        engine.dispose()
        if not is_missing_database_error(exc, raw_url):
            raise
        create_database_if_missing(raw_url)
        engine = create_engine(sa_url, poolclass=pool.NullPool)
        return engine, engine.connect()


def run_migrations_online() -> None:
    raw_url = get_settings().resolved_database_url
    connectable, connection = _open_migration_connection(raw_url)
    try:
        with connection:
            context.configure(connection=connection, target_metadata=target_metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
