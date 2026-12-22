"""数据库初始化辅助：仅在目标库不存在时通过 postgres 维护库自动创建。"""

from __future__ import annotations

from urllib.parse import unquote, urlsplit, urlunsplit

import psycopg
from loguru import logger
from psycopg import sql

_MAINTENANCE_DB = "postgres"
_SQLSTATE_INVALID_CATALOG = "3D000"


def parse_database_target(database_url: str) -> tuple[str, str] | None:
    """解析目标库名与同实例 postgres 维护库连接串；目标已是 postgres 或为空时返回 None。"""
    parts = urlsplit(database_url)
    db_name = unquote(parts.path.lstrip("/"))
    if not db_name or db_name == _MAINTENANCE_DB:
        return None
    scheme = "postgresql" if parts.scheme.startswith("postgres") else parts.scheme
    maintenance_url = urlunsplit(
        (scheme, parts.netloc, f"/{_MAINTENANCE_DB}", parts.query, parts.fragment)
    )
    return db_name, maintenance_url


def is_missing_database_error(exc: BaseException, database_url: str) -> bool:
    """判断连接异常是否为 PostgreSQL 目标数据库不存在（SQLSTATE 3D000）。"""
    parsed = parse_database_target(database_url)
    if parsed is None:
        return False
    db_name, _ = parsed
    orig = getattr(exc, "orig", exc)
    if getattr(orig, "sqlstate", None) == _SQLSTATE_INVALID_CATALOG:
        return True
    message = f"{orig} {exc}"
    lowered = message.lower()
    return f'"{db_name}"' in message and ("does not exist" in lowered or "不存在" in message)


def create_database_if_missing(database_url: str) -> bool:
    """连接维护库检查并创建目标数据库；本次新建返回 True，已存在或无需创建返回 False。"""
    parsed = parse_database_target(database_url)
    if parsed is None:
        return False
    db_name, maintenance_url = parsed
    with psycopg.connect(maintenance_url, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,))
        if cur.fetchone() is not None:
            return False
        try:
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
        except psycopg.errors.DuplicateDatabase:
            # 多实例并发执行迁移时容忍并发建库竞态
            return False
        logger.info("auto_created_database db={}", db_name)
        return True
