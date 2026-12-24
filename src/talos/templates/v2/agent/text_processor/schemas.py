"""text_processor 示例智能体的边界输入与输出模型。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class TextProcessorTaskMetadata(BaseModel):
    """边界校验后的 text_processor 任务元数据（同时作为上游能力发现的 input_schema）。"""

    text: str = Field(
        ...,
        min_length=1,
        description="待处理的原始文本内容，不能为空白字符",
    )
    mode: Literal["summary", "keywords", "normalize"] = Field(
        default="summary",
        description=(
            "处理模式：summary（摘要提炼）/ keywords（关键词提取）/ "
            "normalize（空白与排版规范化）"
        ),
    )
    enable_thinking_stream: bool = Field(
        default=True,
        description="是否开启节点思维链 SSE 流式推送",
    )

    @field_validator("text")
    @classmethod
    def _ensure_non_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text 不能为空白字符")
        return value


class TextProcessorResult(BaseModel):
    """text_processor 任务结构化输出结果（同时作为上游能力发现的 output_schema）。"""

    mode: str = Field(..., description="实际执行的处理模式")
    summary: str = Field(..., description="处理后的摘要、关键词汇总或规范化文本")
    word_count: int = Field(..., ge=0, description="清洗后文本的分词计数")
    char_count: int = Field(..., ge=0, description="清洗后文本的字符总数")
    keywords: list[str] = Field(
        default_factory=list,
        description="从输入文本中提取的核心关键词列表",
    )
    used_llm: bool = Field(
        default=False,
        description="本次执行是否调用了外部大模型（false 表示本地确定性回退）",
    )


class TextProcessorQueryDetail(BaseModel):
    """text_processor 任务统一查询响应详情。"""

    task_id: str
    task_status: str
    progress: int = 0
    failed_reason: str = ""
    result: dict[str, Any] = Field(default_factory=dict)
    workflow_nodes: list[dict[str, Any]] = Field(default_factory=list)
    workflow_tree: list[dict[str, Any]] = Field(default_factory=list)
