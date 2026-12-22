"""talos new — 交互式或参数化创建基于 V2 架构的新 AI Agent 项目。"""

from __future__ import annotations

from typing import Annotated

import questionary
import typer
from questionary import Choice, Separator
from rich.console import Console
from rich.panel import Panel

from talos.generators.project import VALID_TEMPLATES, generate_project

console = Console()

TEMPLATE_CHOICES = [
    Choice(
        title="Minimal  — PostgreSQL 16 + Procrastinate 队列 + 思维链 SSE + 确定性示例",
        value="minimal",
    ),
    Choice(
        title="Standard — Minimal + pydantic-ai & pydantic-graph + StepTracer 思考流（推荐）",
        value="standard",
    ),
    Choice(
        title="Full     — Standard + RAG 知识库客户端 + Word/Excel 文档解析 + Auth 认证",
        value="full",
    ),
]

LLM_PROVIDER_CHOICES = [
    Separator("── OpenAI 兼容协议 (pydantic-ai) ──"),
    Choice(title="OpenAI 兼容网关 (Qwen / DeepSeek / OpenAI / vLLM)", value="openai"),
    Choice(title="自定义 OpenAI 兼容端点", value="custom"),
    Separator("── ── ── ── ── ──"),
    Choice(title="跳过，稍后手动配置 .env.local", value="skip"),
]


def _collect_llm_config(llm_provider: str) -> dict[str, str]:
    """收集 OpenAI 兼容模型连接信息。"""
    base_url_default = "https://api.openai.com/v1" if llm_provider == "openai" else ""
    model_default = "qwen3-max" if llm_provider == "openai" else ""

    base_url = questionary.text("LLM Base URL:", default=base_url_default).ask()
    if base_url is None:
        return {}
    api_key = questionary.password("LLM API Key:").ask()
    if api_key is None:
        return {}
    model_name = questionary.text("LLM Model Name:", default=model_default).ask()
    if model_name is None:
        return {}

    return {
        "base_url": base_url.strip(),
        "api_key": api_key.strip(),
        "model_name": model_name.strip(),
    }


def _exit_if_cancelled(value: object) -> None:
    if value is None:
        console.print("[yellow]已取消[/yellow]")
        raise typer.Exit(0)


def new_command(
    project_name: Annotated[str, typer.Argument(help="新项目目录名")],
    template: Annotated[
        str | None,
        typer.Option("--template", "-t", help="项目模板: minimal / standard / full"),
    ] = None,
    pg_db: Annotated[
        str | None,
        typer.Option("--pg-db", help="PostgreSQL 数据库名（默认与项目标识一致）"),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option("--port", "-p", help="API 服务端口（默认 19999）"),
    ] = None,
    queues: Annotated[
        str | None,
        typer.Option("--queues", help="Worker 逻辑队列配置（默认 interactive:8,batch:4）"),
    ] = None,
    auth: Annotated[
        bool | None,
        typer.Option("--auth/--no-auth", help="是否默认开启接口 Token 鉴权"),
    ] = None,
    thinking: Annotated[
        bool | None,
        typer.Option("--thinking/--no-thinking", help="是否默认开启思维链流式推送"),
    ] = None,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="非交互模式，未显式传入的选项全部使用默认值"),
    ] = False,
) -> None:
    """创建新的 V2 架构 AI Agent 项目（支持交互向导或非交互参数模式）。"""
    console.print(
        Panel.fit(
            "[bold cyan]Talos[/bold cyan] — AI Agent 脚手架 (V2)",
            subtitle="PostgreSQL 16 + Procrastinate + pydantic-ai",
        )
    )

    project_slug = project_name.replace("-", "_").replace(" ", "_").lower()

    if template is not None:
        resolved_template = template.strip().lower()
        if resolved_template not in VALID_TEMPLATES:
            console.print(
                f"[red]无效的模板 '{template}'，可选: minimal / standard / full[/red]"
            )
            raise typer.Exit(1)
    elif yes:
        resolved_template = "standard"
    else:
        resolved_template = questionary.select(
            "选择项目模板:",
            choices=TEMPLATE_CHOICES,
            default="standard",
            use_indicator=True,
        ).ask()
        _exit_if_cancelled(resolved_template)

    llm_provider = "skip"
    llm_config: dict[str, str] = {}
    if resolved_template in {"standard", "full"} and not yes:
        llm_provider = questionary.select(
            "选择 LLM Provider:",
            choices=LLM_PROVIDER_CHOICES,
            use_indicator=True,
        ).ask()
        _exit_if_cancelled(llm_provider)
        if llm_provider != "skip":
            console.print(f"\n[bold]配置 {llm_provider} 连接信息:[/bold]")
            llm_config = _collect_llm_config(llm_provider)
            if not llm_config:
                llm_provider = "skip"
                console.print("[dim]LLM 配置已跳过[/dim]")

    if auth is not None:
        auth_enabled = auth
    elif yes:
        auth_enabled = False
    else:
        auth_enabled = questionary.confirm("是否默认启用认证模块?", default=False).ask()
        _exit_if_cancelled(auth_enabled)

    default_thinking = resolved_template in {"standard", "full"}
    if thinking is not None:
        thinking_enabled = thinking
    elif yes:
        thinking_enabled = default_thinking
    else:
        thinking_enabled = questionary.confirm(
            "是否默认开启思维链 SSE 流式推送?",
            default=default_thinking,
        ).ask()
        _exit_if_cancelled(thinking_enabled)

    if pg_db is not None:
        resolved_pg_db = pg_db.strip()
    elif yes:
        resolved_pg_db = project_slug
    else:
        resolved_pg_db = questionary.text("PostgreSQL 数据库名:", default=project_slug).ask()
        _exit_if_cancelled(resolved_pg_db)

    if port is not None:
        resolved_port = port
    elif yes:
        resolved_port = 19999
    else:
        raw_port = questionary.text("API 服务端口:", default="19999").ask()
        _exit_if_cancelled(raw_port)
        resolved_port = int(str(raw_port).strip())

    if queues is not None:
        resolved_queues = queues.strip()
    elif yes:
        resolved_queues = "interactive:8,batch:4"
    else:
        resolved_queues = questionary.text(
            "Worker 逻辑队列配置 (name:concurrency,...):",
            default="interactive:8,batch:4",
        ).ask()
        _exit_if_cancelled(resolved_queues)

    context = {
        "project_name": project_name,
        "project_slug": project_slug,
        "template": resolved_template,
        "llm_provider": "openai" if llm_provider in {"skip", "custom"} else llm_provider,
        "llm_configured": llm_provider != "skip",
        "auth_enabled": bool(auth_enabled),
        "thinking_stream_enabled": bool(thinking_enabled),
        "pg_db_name": resolved_pg_db,
        "server_port": resolved_port,
        "worker_queues": resolved_queues,
        "llm_base_url": llm_config.get("base_url", ""),
        "llm_api_key": llm_config.get("api_key", ""),
        "llm_model_name": llm_config.get("model_name", ""),
    }

    generate_project(context)
