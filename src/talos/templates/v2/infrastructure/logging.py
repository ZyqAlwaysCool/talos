"""Loguru 日志初始化配置、标准库日志拦截与 trace_id/task_id 上下文管理。"""

from __future__ import annotations

import inspect
import logging
import sys
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any

from loguru import logger

_trace_id_var: ContextVar[str] = ContextVar("trace_id", default="")
_task_id_var: ContextVar[str] = ContextVar("task_id", default="")

_CONSOLE_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
    "<level>{level: <8}</level> | "
    "trace_id={extra[trace_id]} task_id={extra[task_id]} | "
    "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
    "<level>{message}</level>"
)

_FILE_FORMAT = (
    "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | "
    "trace_id={extra[trace_id]} task_id={extra[task_id]} | "
    "{name}:{function}:{line} - {message}"
)

_INTERCEPTED_LOGGERS = (
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
    "procrastinate",
)
_QUIET_THIRD_PARTY_LOGGERS = ("httpx", "httpcore")


class _InterceptHandler(logging.Handler):
    """将标准库 logging（如 uvicorn、procrastinate）统一转发至 Loguru。"""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame = inspect.currentframe()
        depth = 0
        while frame is not None:
            filename = frame.f_code.co_filename
            is_logging = filename == logging.__file__
            is_frozen = "importlib" in filename and "_bootstrap" in filename
            if depth > 0 and not (is_logging or is_frozen):
                break
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def _install_stdlib_intercept(level: str) -> None:
    """将标准库根 logger 及常用框架 logger 收口到 Loguru，避免绕过轮转写到 stderr。"""
    handler = _InterceptHandler()
    logging.basicConfig(handlers=[handler], level=level, force=True)
    for name in _INTERCEPTED_LOGGERS:
        target = logging.getLogger(name)
        target.handlers = [handler]
        target.setLevel(level)
        target.propagate = False
    for name in _QUIET_THIRD_PARTY_LOGGERS:
        # 避免底层 HTTP 客户端在 INFO 级别打印原始 URL（可能含敏感查询参数）
        logging.getLogger(name).setLevel(logging.WARNING)


def set_trace_id(trace_id: str) -> Token[str]:
    return _trace_id_var.set(trace_id)


def reset_trace_id(token: Token[str]) -> None:
    _trace_id_var.reset(token)


def set_task_id(task_id: str) -> Token[str]:
    return _task_id_var.set(task_id)


def reset_task_id(token: Token[str]) -> None:
    _task_id_var.reset(token)


def setup_logging(
    level: str = "INFO",
    log_dir: str = "logs",
    file_suffix: str = "",
    *,
    console: bool = True,
) -> None:
    """配置 Loguru 日志输出（按天带日期命名轮转），并拦截标准库 logging。"""
    log_path = Path(log_dir)
    log_path.mkdir(parents=True, exist_ok=True)
    log_level = level.upper()

    def _patcher(record: Any) -> None:
        extra = record["extra"]
        extra.setdefault("trace_id", _trace_id_var.get())
        extra.setdefault("task_id", _task_id_var.get())

    logger.remove()
    logger.configure(patcher=_patcher)
    if console:
        logger.add(sys.stderr, level=log_level, format=_CONSOLE_FORMAT, backtrace=False)
    logger.add(
        str(log_path / f"app{file_suffix}_{{time:YYYY-MM-DD}}.log"),
        level=log_level,
        format=_FILE_FORMAT,
        rotation="00:00",
        retention="30 days",
        encoding="utf-8",
        enqueue=False,
        backtrace=False,
    )
    _install_stdlib_intercept(log_level)
