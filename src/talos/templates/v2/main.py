"""API 服务启动入口。"""

from __future__ import annotations

import uvicorn

from api.app import create_app
from infrastructure.config import get_settings
from infrastructure.logging import setup_logging


def main() -> None:
    settings = get_settings()
    setup_logging(
        level=settings.log_level,
        log_dir=settings.log_dir,
        file_suffix="_api",
        console=settings.log_console_enabled,
    )
    app = create_app(settings)
    uvicorn.run(
        app,
        host=settings.server_host,
        port=settings.server_port,
        log_level=settings.log_level.lower(),
        # 禁用 uvicorn 默认日志配置，避免覆盖 Loguru 标准库日志拦截器并重复写 stderr
        log_config=None,
    )


if __name__ == "__main__":
    main()
