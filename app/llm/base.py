from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class LLMResponse:
    """LLM 调用的结构化返回（支持 function calling）。

    content:    LLM 文本输出（THOUGHT / DECISION 等），无 tool_calls 时为主输出
    tool_calls: 原生 function_call 列表，格式与 OpenAI API tool_calls 一致
                [{"id": "call_xxx", "type": "function",
                  "function": {"name": "...", "arguments": "{...}"}}]
    """
    content: str = ""
    tool_calls: Optional[list[dict]] = None

    @property
    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)

    @classmethod
    def from_content(cls, content: str) -> "LLMResponse":
        """从纯文本构建（兼容旧调用方）。"""
        return cls(content=content, tool_calls=None)

    @classmethod
    def from_tool_calls(cls, tool_calls: list[dict], content: str = "") -> "LLMResponse":
        """从 function_call 列表构建。"""
        return cls(content=content, tool_calls=tool_calls)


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

    async def generate_react(
        self,
        messages: list[dict],
        policy: dict,
        context: dict,
        react_system_prompt: str,
        tools: list[dict] | None = None,
    ) -> LLMResponse:
        """
        ReAct 循环中的单次 LLM 调用。

        返回 LLMResponse:
          - 若 LLM 发起 function_call → tool_calls 非空
          - 若 LLM 输出文本（THOUGHT / DECISION）→ content 有值
          - 两者可同时存在（如 THOUGHT 文本 + 一个 tool_call）

        默认实现：调用 generate() 并包裹为 LLMResponse。
        远程 provider 应 override 以发送 tools + 解析 tool_calls。
        """
        text = await self.generate(messages, policy, context, react_system_prompt)
        return LLMResponse.from_content(text)
