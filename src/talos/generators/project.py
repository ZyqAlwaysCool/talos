"""项目生成器 — 从统一的 V2 模板树按层级渲染完整 AI Agent 项目。"""

from __future__ import annotations

import re
import shutil
import stat
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader
from rich.console import Console

console = Console()

VALID_TEMPLATES = frozenset({"minimal", "standard", "full"})
_ALLOWED_DOTFILES = frozenset(
    {".gitignore", ".dockerignore", ".env.example", ".env.docker.example"}
)
_NON_ALNUM_RE = re.compile(r"[^a-zA-Z0-9]+")


def _to_slug(name: str) -> str:
    """将项目名规范化为合法的 Python snake_case 标识。"""
    cleaned = _NON_ALNUM_RE.sub("_", name.strip()).strip("_").lower()
    return cleaned or "agent_project"


def _to_kebab(name: str) -> str:
    """将项目名规范化为合法的 Docker 服务名与镜像名（kebab-case）。"""
    cleaned = _NON_ALNUM_RE.sub("-", name.strip()).strip("-").lower()
    return cleaned or "agent-project"


def _normalize_context(context: dict[str, Any]) -> dict[str, Any]:
    """补齐模板渲染上下文默认值并计算层级开关。"""
    template_name = str(context["template"]).strip().lower()
    project_name = str(context["project_name"]).strip()
    project_slug = str(context.get("project_slug") or _to_slug(project_name))
    project_kebab = str(context.get("project_kebab") or _to_kebab(project_name))
    include_ai = template_name in {"standard", "full"}
    include_rag = template_name == "full"
    auth_enabled = bool(context.get("auth_enabled", False))
    include_auth = template_name == "full" or auth_enabled
    thinking_enabled = bool(context.get("thinking_stream_enabled", include_ai))

    return {
        **context,
        "project_name": project_name,
        "project_slug": project_slug,
        "project_kebab": project_kebab,
        "template": template_name,
        "include_ai": include_ai,
        "include_rag": include_rag,
        "include_auth": include_auth,
        "auth_enabled": auth_enabled,
        "thinking_stream_enabled": thinking_enabled,
        "pg_db_name": str(context.get("pg_db_name") or project_slug),
        "pg_user": str(context.get("pg_user") or "postgres"),
        "pg_password": str(context.get("pg_password") or "postgres"),
        "server_port": int(context.get("server_port", 19999)),
        "worker_queues": str(context.get("worker_queues") or "interactive:8,batch:4"),
        "llm_provider": str(context.get("llm_provider") or "openai"),
        "default_llm_model": str(context.get("llm_model_name") or "qwen3-max"),
        "pip_index_url": str(context.get("pip_index_url") or ""),
        "uv_index_url": str(context.get("uv_index_url") or ""),
    }


def _should_skip_relpath(rel_posix: str, ctx: dict[str, Any]) -> bool:
    """按模板层级裁剪可选模块文件，避免重复维护多套模板副本。"""
    if not ctx["include_ai"] and (
        rel_posix == "infrastructure/ai"
        or rel_posix.startswith("infrastructure/ai/")
        or rel_posix == "prompts"
        or rel_posix.startswith("prompts/")
    ):
        return True
    if not ctx["include_rag"] and rel_posix in {
        "infrastructure/ai/rag.py",
        "infrastructure/ai/docs.py",
    }:
        return True
    if not ctx["include_auth"] and rel_posix in {
        "api/routers/auth.py",
        "application/auth_service.py.jinja2",
        "infrastructure/database/auth_repo.py",
    }:
        return True
    return False


def generate_project(context: dict[str, Any]) -> None:
    """根据上下文渲染 V2 模板并生成项目到当前工作目录。"""
    template_name = str(context.get("template", "")).strip().lower()
    if template_name not in VALID_TEMPLATES:
        console.print(
            f"[red]无效的模板 '{template_name}'，仅支持: {', '.join(sorted(VALID_TEMPLATES))}[/red]"
        )
        raise SystemExit(1)

    normalized = _normalize_context(context)
    project_name = normalized["project_name"]
    target_dir = Path.cwd() / project_name

    if target_dir.exists():
        console.print(f"[red]目录 {target_dir} 已存在[/red]")
        raise SystemExit(1)

    templates_dir = Path(__file__).resolve().parents[1] / "templates" / "v2"
    if not templates_dir.is_dir():
        console.print(f"[red]V2 模板目录未找到: {templates_dir}[/red]")
        raise SystemExit(1)

    console.print(f"[cyan]正在生成项目: {project_name}[/cyan]")
    console.print(f"  模板: {template_name} (V2: PostgreSQL 16 + Procrastinate)")
    console.print(f"  目标: {target_dir}")

    env = Environment(
        loader=FileSystemLoader(str(templates_dir)),
        autoescape=False,
        keep_trailing_newline=True,
        # 避免 Bash 长度表达式 ${#var} 与 Jinja2 默认注释标签 {# 冲突
        comment_start_string="{##",
        comment_end_string="##}",
    )

    _render_directory(env, templates_dir, templates_dir, target_dir, normalized)

    # 若用户在 CLI 填写了 LLM 连接配置，直接生成可运行的 .env.local
    llm_configured = bool(normalized.get("llm_configured"))
    if llm_configured:
        _write_env_local(target_dir, normalized)

    _print_next_steps(project_name, target_dir, llm_configured=llm_configured)


def _write_env_local(target_dir: Path, ctx: dict[str, Any]) -> None:
    """直接生成 V2 .env.local，写入用户在向导中填写的数据库与 LLM 配置。"""
    auth_flag = "true" if ctx["auth_enabled"] else "false"
    thinking_flag = "true" if ctx["thinking_stream_enabled"] else "false"
    lines = [
        "# ── Talos V2 环境变量（由脚手架自动生成） ──",
        "",
        "# PostgreSQL 16",
        "PG_HOST=127.0.0.1",
        "PG_PORT=5432",
        f"PG_USER={ctx['pg_user']}",
        f"PG_PASSWORD={ctx['pg_password']}",
        f"PG_DB={ctx['pg_db_name']}",
        "",
        "# Server & Logging",
        "SERVER_HOST=0.0.0.0",
        f"SERVER_PORT={ctx['server_port']}",
        "LOG_LEVEL=INFO",
        "LOG_DIR=logs",
        "",
        "# Worker Queues",
        f"WORKER_QUEUES={ctx['worker_queues']}",
        "",
        "# Auth & Thinking Stream",
        f"AUTH_ENABLED={auth_flag}",
        f"THINKING_STREAM_ENABLED={thinking_flag}",
    ]
    if ctx["include_ai"]:
        lines.extend(
            [
                "",
                "# LLM",
                f"LLM_PROVIDER={ctx['llm_provider']}",
                f"LLM_BASE_URL={ctx.get('llm_base_url', '')}",
                f"LLM_API_KEY={ctx.get('llm_api_key', '')}",
                f"LLM_MODEL={ctx.get('llm_model_name') or ctx['default_llm_model']}",
                "LLM_TEMPERATURE=0.2",
                "LLM_MAX_TOKENS=4096",
                "LLM_TIMEOUT=120",
            ]
        )
    (target_dir / ".env.local").write_text("\n".join(lines) + "\n", encoding="utf-8")
    console.print("  [dim].env.local 已生成 (含 LLM 配置)[/dim]")


def _print_next_steps(project_name: str, target_dir: Path, *, llm_configured: bool) -> None:
    """输出 V2 项目的本地启动与容器部署指引。"""
    console.print(f"\n[green]✔ 项目已创建在 {target_dir}[/green]")
    console.print("\n[bold]下一步 (本地开发):[/bold]")
    console.print(f"  cd {project_name}")
    console.print("  uv sync")
    if llm_configured:
        console.print("  ./scripts/start.sh          # 自动建库迁移并启动 API + Worker")
        console.print("  [dim](LLM 与 PG 默认配置已写入 .env.local，可按需修改)[/dim]")
    else:
        console.print("  cp .env.example .env.local  # 填入 PostgreSQL / LLM 配置")
        console.print("  ./scripts/start.sh          # 自动建库迁移并启动 API + Worker")
    console.print("\n[dim]或使用 Docker Compose (amd64 / arm64, 支持 --pg bundled|external):[/dim]")
    console.print("  cp .env.docker.example .env.docker")
    console.print("  docker compose --env-file .env.docker up -d")
    console.print("  ./scripts/build.sh --platform amd64 --tag v1.0.0 --pg bundled")
    console.print("  ./scripts/build.sh --platform arm64 --tag v1.0.0-arm64 --pg external")


def _render_directory(
    env: Environment,
    template_root: Path,
    src_dir: Path,
    dst_dir: Path,
    context: dict[str, Any],
) -> None:
    """递归遍历模板目录：仅对 .jinja2 文件执行模板渲染，其余文件原样复制。"""
    dst_dir.mkdir(parents=True, exist_ok=True)

    for item in sorted(src_dir.iterdir()):
        if item.name == "__pycache__":
            continue
        base_name = item.name[: -len(".jinja2")] if item.name.endswith(".jinja2") else item.name
        if item.name.startswith(".") and base_name not in _ALLOWED_DOTFILES:
            continue

        rel_posix = item.relative_to(template_root).as_posix()
        if _should_skip_relpath(rel_posix, context):
            continue

        dst_path = dst_dir / base_name
        if item.is_dir():
            _render_directory(env, template_root, item, dst_path, context)
        else:
            _write_template_file(env, rel_posix, item, dst_path, context)


def _write_template_file(
    env: Environment,
    rel_posix: str,
    src_path: Path,
    dst_path: Path,
    context: dict[str, Any],
) -> None:
    """渲染单个 .jinja2 模板或原样复制静态文件，并保留 shell 脚本可执行权限。"""
    if src_path.name.endswith(".jinja2"):
        rendered = env.get_template(rel_posix).render(**context)
        dst_path.write_text(rendered, encoding="utf-8")
    else:
        shutil.copy2(src_path, dst_path)

    if dst_path.suffix == ".sh":
        mode = dst_path.stat().st_mode
        dst_path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
