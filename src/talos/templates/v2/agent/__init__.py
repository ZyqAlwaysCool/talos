"""智能体业务域统一注册入口。"""

from __future__ import annotations

from agent.text_processor import register_text_processor_agent
from application.registry import AgentRegistry


def register_all_agents(registry: AgentRegistry) -> None:
    """向全局注册表挂载全部业务智能体规格。"""
    register_text_processor_agent(registry)
