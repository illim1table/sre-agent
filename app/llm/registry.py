"""
LLM Provider 注册中心 —— 按 session 选择 provider，管理 API Key 内存存储。

- API Key 仅保存在内存，永不写入 DB 或日志
- Provider 实例按 session 缓存，配置变更时自动失效
- 支持 local / deepseek / openai 三种 provider
"""

from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.llm.base import LLMProvider
from app.llm.local import LocalRuleBasedProvider

logger = logging.getLogger(__name__)

# ── In-memory state (NEVER persisted) ─────────────────────────────────
_providers: dict[str, LLMProvider] = {}  # session_id → provider instance
_api_keys: dict[str, str] = {}           # session_id → api_key

DEFAULT_CONFIG = {
    "provider": "local",
    "base_url": "",
    "model": "",
}


async def get_provider(
    session_id: str,
    db: AsyncSession,
    llm_config: Optional[dict] = None,
) -> LLMProvider:
    """返回 session 对应的 LLM provider 实例。未配置则返回 local provider。"""
    if session_id in _providers:
        return _providers[session_id]

    config = llm_config or DEFAULT_CONFIG
    if not config or config.get("provider", "local") == "local":
        provider = LocalRuleBasedProvider()
    else:
        provider = _build_remote_provider(session_id, config)

    _providers[session_id] = provider
    return provider


def set_session_config(session_id: str, config: dict):
    """更新 session 的 LLM 配置并刷新缓存。

    config 可包含: provider, base_url, model, api_key
    - provider/base_url/model 通过 DB 持久化（调用方负责）
    - api_key 仅保存在内存
    """
    # 内存中保存 api_key
    if config.get("api_key"):
        _api_keys[session_id] = config["api_key"]
    elif "api_key" in config and config["api_key"] == "":
        _api_keys.pop(session_id, None)  # 清除 key

    # 失效缓存的 provider 实例，下次 get_provider 时重建
    _providers.pop(session_id, None)
    logger.info("LLM config updated for session=%s provider=%s", session_id, config.get("provider", "local"))


def get_api_key(session_id: str) -> str:
    """获取 session 对应的 API Key（仅内存）。"""
    return _api_keys.get(session_id, "")


def clear_session(session_id: str):
    """清除 session 的所有内存状态。"""
    _providers.pop(session_id, None)
    _api_keys.pop(session_id, None)


def get_memory_config(session_id: str) -> dict:
    """返回仅内存中的配置片段（api_key 是否存在）。"""
    return {
        "has_api_key": bool(_api_keys.get(session_id, "")),
    }


# ── internal ──────────────────────────────────────────────────────────

def _build_remote_provider(session_id: str, config: dict) -> LLMProvider:
    provider_type = config.get("provider", "local")
    api_key = _api_keys.get(session_id, "")
    base_url = config.get("base_url", "")
    model = config.get("model", "")

    if provider_type == "deepseek":
        from app.llm.deepseek import DeepSeekProvider
        return DeepSeekProvider(api_key=api_key, base_url=base_url, model=model)

    elif provider_type == "openai":
        from app.llm.openai import OpenAIProvider
        return OpenAIProvider(api_key=api_key, base_url=base_url, model=model)

    else:
        logger.warning("Unknown provider '%s', falling back to local", provider_type)
        return LocalRuleBasedProvider()
