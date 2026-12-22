"""text_processor 示例智能体的边界输入与输出模型。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class TextProcessorTaskMetadata(BaseModel):
    """边界校验后的 text_processor 任务元数据。"""

    text: str = Field(..., min_length=1, description="待处理文本")
    mode: Literal["summary", "keywords", "normalize"] = Field(
        default="summary",
        description="处理模式：summary / keywords / normalize",
    )
    enable_thinking_stream: bool = Field(
        default=True,
        description="是否开启思维链流式推送",
    )


class TextProcessorResult(BaseModel):
    """text_processor 任务结构化输出结果。"""

    mode: str
    summary: str
    word_count: int
    char_count: int
    keywords: list[str] = Field(default_factory=list)
    used_llm: bool = False


class TextProcessorQueryDetail(BaseModel):
    """text_processor 任务统一查询响应详情。"""

    task_id: str
    task_status: str
    progress: int = 0
    failed_reason: str = ""
    result: dict[str, Any] = Field(default_factory=dict)
    workflow_nodes: list[dict[str, Any]] = Field(default_factory=list)
    workflow_tree: list[dict[str, Any]] = Field(default_factory=list)
