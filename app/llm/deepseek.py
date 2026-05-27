"""
DeepSeek LLM Provider — OpenAI-compatible Chat Completions 风格。

默认 Base URL: https://api.deepseek.com/v1
默认模型: deepseek-chat

环境变量:
  DEEPSEEK_API_KEY  — API Key（优先于前端输入）
  DEEPSEEK_BASE_URL — 自定义 Base URL
"""

from __future__ import annotations

import os

from app.llm._openai_compatible import OpenAICompatibleProvider

DEEPSEEK_DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEEPSEEK_DEFAULT_MODEL = "deepseek-chat"


class DeepSeekProvider(OpenAICompatibleProvider):
    """DeepSeek Chat 提供者，使用 OpenAI-compatible API。"""

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "",
        model: str = "",
        **kwargs,
    ):
        super().__init__(
            api_key=api_key or os.getenv("DEEPSEEK_API_KEY", ""),
            base_url=base_url or os.getenv("DEEPSEEK_BASE_URL", DEEPSEEK_DEFAULT_BASE_URL),
            model=model or DEEPSEEK_DEFAULT_MODEL,
            **kwargs,
        )
