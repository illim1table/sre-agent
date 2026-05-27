from abc import ABC, abstractmethod
from typing import Optional


class LLMProvider(ABC):
    """可插拔的 LLM 接口。替换为真实模型时只需实现此接口。"""

    @abstractmethod
    async def generate(
        self,
        messages: list[dict],
        policy: dict,
        context: dict,
        system_prompt: str,
    ) -> str:
        """
        messages: [{"role":"user"|"agent"|"system", "content":"..."}]
        policy: 当前 session 的 policy 对象
        context: 额外上下文（如 tool_result）
        system_prompt: SYSTEM_PROMPT.txt 的完整内容
        返回: A-H 格式的完整响应文本
        """
        ...

    @abstractmethod
    async def generate_next_round(
        self,
        messages: list[dict],
        policy: dict,
        context: dict,
        tool_results: list[dict],
        system_prompt: str,
    ) -> str:
        """基于 tool_result 产生下一轮诊断"""
        ...
