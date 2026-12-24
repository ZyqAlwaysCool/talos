"""talos create — 在已有 V2 项目中生成业务域 Agent 骨架。"""

from __future__ import annotations

from typing import Annotated

import questionary
import typer
from questionary import Choice
from rich.console import Console

from talos.generators.agent import VALID_AGENT_TYPES, generate_agent

create_app = typer.Typer(help="在已有项目中生成代码骨架", no_args_is_help=True)
console = Console()


@create_app.command(name="agent")
def create_agent(
    name: Annotated[str, typer.Argument(help="新 Agent 业务域名称（如 invoice-review）")],
    agent_type: Annotated[
        str | None,
        typer.Option("--type", "-t", help="Agent 类型: simple / workflow"),
    ] = None,
    queue: Annotated[
        str | None,
        typer.Option("--queue", "-q", help="绑定的逻辑队列名（如 interactive / batch）"),
    ] = None,
    description: Annotated[
        str | None,
        typer.Option(
            "--description",
            "-d",
            help="Agent 能力说明（供上游主 Agent 调度感知；留空则生成 TODO 占位符）",
        ),
    ] = None,
) -> None:
    """在已有 V2 项目中创建新的 `agent/<name>/` 业务域骨架。"""
    interactive = agent_type is None or queue is None
    if agent_type is not None:
        resolved_type = agent_type.strip().lower()
        if resolved_type not in VALID_AGENT_TYPES:
            console.print(f"[red]无效的类型 '{agent_type}'，可选: simple / workflow[/red]")
            raise typer.Exit(1)
    else:
        resolved_type = questionary.select(
            "选择 Agent 类型:",
            choices=[
                Choice(
                    title="Workflow — 多阶段 pydantic-graph DAG + StepTracer（推荐）",
                    value="workflow",
                ),
                Choice(title="Simple   — 单步图节点 / 单次 LLM 调用", value="simple"),
            ],
            use_indicator=True,
        ).ask()
        if resolved_type is None:
            console.print("[yellow]已取消[/yellow]")
            raise typer.Exit(0)

    if queue is not None:
        resolved_queue = queue.strip()
    else:
        resolved_queue = questionary.select(
            "选择绑定的逻辑队列:",
            choices=[
                Choice(title="interactive — 短/中耗时交互型任务（默认）", value="interactive"),
                Choice(title="batch       — 长耗时批量型任务", value="batch"),
            ],
            use_indicator=True,
        ).ask()
        if resolved_queue is None:
            console.print("[yellow]已取消[/yellow]")
            raise typer.Exit(0)

    if description is not None:
        resolved_description = description.strip()
    elif interactive:
        answer = questionary.text(
            "输入 Agent 能力说明（供上游主 Agent 调度使用，可直接回车留空稍后补全）:",
            default="",
        ).ask()
        if answer is None:
            console.print("[yellow]已取消[/yellow]")
            raise typer.Exit(0)
        resolved_description = answer.strip()
    else:
        resolved_description = ""

    generate_agent(
        name,
        agent_type=resolved_type,
        queue_name=resolved_queue,
        description=resolved_description,
    )
