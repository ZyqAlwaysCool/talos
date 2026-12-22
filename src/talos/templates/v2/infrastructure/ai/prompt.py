"""提示词文件分段解析与模板变量渲染工具。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SECTION_HEADERS = {
    "# system": "system",
    "# user": "user",
    "# output_schema": "output_schema",
}


@dataclass(frozen=True, slots=True)
class PromptSections:
    """提示词三段式结构（系统提示、用户提示、输出模式说明）。"""

    system: str = ""
    user: str = ""
    output_schema: str = ""


def load_prompt(prompt_dir: Path, name: str) -> PromptSections:
    """按标题分段读取 prompts/<domain>/<name>.md 文件。"""
    path = prompt_dir / f"{name}.md"
    if not path.exists():
        raise FileNotFoundError(f"Prompt file not found: {path}")

    buckets: dict[str, list[str]] = {"system": [], "user": [], "output_schema": []}
    current: str | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        section = _SECTION_HEADERS.get(line.strip().lower())
        if section is not None:
            current = section
            continue
        if current is not None:
            buckets[current].append(line)

    return PromptSections(
        system="\n".join(buckets["system"]).strip(),
        user="\n".join(buckets["user"]).strip(),
        output_schema="\n".join(buckets["output_schema"]).strip(),
    )


def render_template(text: str, variables: dict[str, Any]) -> str:
    """将文本中的 {{key}} 占位符替换为对应变量字符串。"""
    rendered = text
    for key, value in variables.items():
        rendered = rendered.replace(f"{{{{{key}}}}}", str(value))
    return rendered


def render_prompt(prompt_dir: Path, name: str, variables: dict[str, Any]) -> PromptSections:
    """加载指定提示词文件并完成全部分段的模板渲染。"""
    sections = load_prompt(prompt_dir, name)
    return PromptSections(
        system=render_template(sections.system, variables),
        user=render_template(sections.user, variables),
        output_schema=render_template(sections.output_schema, variables),
    )
