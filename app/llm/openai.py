"""
OpenAI GPT LLM Provider — 官方 OpenAI Chat Completions。

默认 Base URL: https://api.openai.com/v1
默认模型: gpt-4o-mini

环境变量:
  OPENAI_API_KEY  — API Key（优先于前端输入）
  OPENAI_BASE_URL — 自定义 Base URL
"""

from __future__ import annotations

import os

from app.llm._openai_compatible import OpenAICompatibleProvider

OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"
OPENAI_DEFAULT_MODEL = "gpt-4o-mini"


class OpenAIProvider(OpenAICompatibleProvider):
    """OpenAI GPT 提供者，使用官方 Chat Completions API。"""

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "",
        model: str = "",
        **kwargs,
    ):
        super().__init__(
            api_key=api_key or os.getenv("OPENAI_API_KEY", ""),
            base_url=base_url or os.getenv("OPENAI_BASE_URL", OPENAI_DEFAULT_BASE_URL),
            model=model or OPENAI_DEFAULT_MODEL,
            **kwargs,
        )
