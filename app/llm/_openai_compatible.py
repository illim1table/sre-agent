"""
OpenAI-compatible Chat Completions 通用实现。
DeepSeek / OpenAI GPT 均使用此基类，仅默认 URL 和模型名不同。
"""

from __future__ import annotations

import logging
import re
from typing import Optional

import httpx

from app.llm.base import LLMProvider, LLMResponse

logger = logging.getLogger(__name__)

_DEFAULT_TEMPERATURE = 0.2
_DEFAULT_MAX_TOKENS = 1500
_DEFAULT_TIMEOUT = 60.0  # seconds


class OpenAICompatibleProvider(LLMProvider):
    """通过 OpenAI-compatible Chat Completions API 调用远程 LLM。"""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        temperature: float = _DEFAULT_TEMPERATURE,
        max_tokens: int = _DEFAULT_MAX_TOKENS,
        timeout: float = _DEFAULT_TIMEOUT,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout

    # ── public interface ──────────────────────────────────────────────

    async def generate(
        self,
        messages: list[dict],
        policy: dict,
        context: dict,
        system_prompt: str,
    ) -> str:
        payload = self._build_payload(messages, policy, context, system_prompt)
        return await self._call_api(payload)

    async def generate_next_round(
        self,
        messages: list[dict],
        policy: dict,
        context: dict,
        tool_results: list[dict],
        system_prompt: str,
    ) -> str:
        extra_context = dict(context)
        extra_context["_tool_results"] = tool_results
        payload = self._build_payload(messages, policy, extra_context, system_prompt)
        return await self._call_api(payload)

    async def generate_react(
        self,
        messages: list[dict],
        policy: dict,
        context: dict,
        react_system_prompt: str,
        tools: list[dict] | None = None,
    ) -> LLMResponse:
        """ReAct 循环专用的 function calling 调用。

        发送 tools 定义给 LLM，解析返回的 content + tool_calls。
        """
        api_messages: list[dict] = []

        # system prompt
        sys_text = react_system_prompt
        if policy:
            sys_text += f"\n\n[当前策略约束]\n{self._format_policy(policy)}"
        if context:
            ctx_no_internal = {k: v for k, v in context.items() if not k.startswith("_")}
            if ctx_no_internal:
                sys_text += f"\n\n[当前上下文]\n{self._format_context(ctx_no_internal)}"
        api_messages.append({"role": "system", "content": sys_text})

        # history — ReAct format uses assistant for Thought/Action, user for Observation
        for m in messages:
            role = m.get("role", "user")
            if role == "agent":
                role = "assistant"
            elif role not in ("user", "assistant", "system"):
                role = "user"
            api_messages.append({"role": role, "content": m.get("content", "")})

        payload: dict = {
            "model": self.model,
            "messages": api_messages,
            "temperature": 0.1,
            "max_tokens": 2048,
        }

        if tools:
            payload["tools"] = tools
            # 不强制 tool_choice，让 LLM 自主决定何时调用工具 vs 输出 DECISION 文本

        return await self._call_react_api(payload)

    # ── internal ──────────────────────────────────────────────────────

    def _build_payload(
        self,
        messages: list[dict],
        policy: dict,
        context: dict,
        system_prompt: str,
    ) -> dict:
        api_messages: list[dict] = []

        # system prompt
        sys_text = system_prompt
        if policy:
            sys_text += f"\n\n[当前策略约束]\n{self._format_policy(policy)}"
        if context:
            ctx_no_internal = {k: v for k, v in context.items() if not k.startswith("_")}
            if ctx_no_internal:
                sys_text += f"\n\n[当前上下文]\n{self._format_context(ctx_no_internal)}"
        api_messages.append({"role": "system", "content": sys_text})

        # history
        for m in messages:
            role = m.get("role", "user")
            if role == "agent":
                role = "assistant"
            elif role not in ("user", "assistant", "system"):
                role = "user"
            api_messages.append({"role": role, "content": m.get("content", "")})

        # tool_results context
        tool_results = context.get("_tool_results", [])
        if tool_results:
            results_text = "\n".join(
                f"[STEP {tr.get('step', '?')} 执行结果] "
                f"exit_code={tr.get('exit_code', '?')} "
                f"stdout={str(tr.get('stdout', ''))[:800]} "
                f"stderr={str(tr.get('stderr', ''))[:200]}"
                for tr in tool_results
            )
            api_messages.append({
                "role": "system",
                "content": f"[上一轮工具执行结果]\n{results_text}\n请基于以上结果继续诊断。",
            })

        return {
            "model": self.model,
            "messages": api_messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }

    async def _call_api(self, payload: dict) -> str:
        if not self.api_key or not self.api_key.strip():
            raise LLMAPIError("API Key 未配置", status=401)

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        # safe log — never log the key
        safe_url = self._redact_url(url)
        logger.info("LLM call: url=%s model=%s msg_count=%d",
                     safe_url, self.model, len(payload.get("messages", [])))

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(url, json=payload, headers=headers)

            if resp.status_code == 401:
                logger.error("LLM auth failed (401) for model=%s", self.model)
                raise LLMAPIError("API Key 无效或未配置 (401)", status=401)
            if resp.status_code == 429:
                logger.error("LLM rate limited (429) for model=%s", self.model)
                raise LLMAPIError("API 速率限制 (429)，请稍后重试或切换 provider", status=429)
            if resp.status_code >= 500:
                logger.error("LLM server error (%d) for model=%s", resp.status_code, self.model)
                raise LLMAPIError(f"远程服务异常 ({resp.status_code})", status=resp.status_code)

            resp.raise_for_status()
            data = resp.json()

            choices = data.get("choices", [])
            if not choices:
                raise LLMAPIError("LLM 返回空 choices", status=0)

            content = choices[0].get("message", {}).get("content", "")
            if not content:
                logger.warning("LLM returned empty content for model=%s", self.model)

            return content

        except httpx.TimeoutException:
            logger.error("LLM timeout for model=%s url=%s", self.model, safe_url)
            raise LLMAPIError(f"请求超时 (>{self.timeout}s)", status=0)
        except httpx.NetworkError as e:
            logger.error("LLM network error for model=%s: %s", self.model, e)
            raise LLMAPIError(f"网络错误: {e}", status=0)
        except LLMAPIError:
            raise
        except Exception as e:
            logger.error("LLM unexpected error for model=%s: %s", self.model, e)
            raise LLMAPIError(f"未知错误: {e}", status=0)

    async def _call_react_api(self, payload: dict) -> LLMResponse:
        """发送 ReAct 请求并解析 function calling 响应。

        与 _call_api 不同，此方法返回完整的 LLMResponse（含 tool_calls），
        而非仅提取 content 文本。
        """
        if not self.api_key or not self.api_key.strip():
            raise LLMAPIError("API Key 未配置", status=401)

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        safe_url = self._redact_url(url)
        logger.info("LLM ReAct call: url=%s model=%s msg_count=%d has_tools=%s",
                     safe_url, self.model, len(payload.get("messages", [])),
                     bool(payload.get("tools")))

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(url, json=payload, headers=headers)

            if resp.status_code == 401:
                raise LLMAPIError("API Key 无效或未配置 (401)", status=401)
            if resp.status_code == 429:
                raise LLMAPIError("API 速率限制 (429)，请稍后重试或切换 provider", status=429)
            if resp.status_code >= 500:
                raise LLMAPIError(f"远程服务异常 ({resp.status_code})", status=resp.status_code)

            resp.raise_for_status()
            data = resp.json()

            choices = data.get("choices", [])
            if not choices:
                raise LLMAPIError("LLM 返回空 choices", status=0)

            message = choices[0].get("message", {})
            content = message.get("content", "") or ""
            tool_calls = message.get("tool_calls") or None

            if not content and not tool_calls:
                logger.warning("LLM returned empty content and no tool_calls for model=%s", self.model)

            return LLMResponse(content=content, tool_calls=tool_calls)

        except httpx.TimeoutException:
            logger.error("LLM timeout for model=%s url=%s", self.model, safe_url)
            raise LLMAPIError(f"请求超时 (>{self.timeout}s)", status=0)
        except httpx.NetworkError as e:
            logger.error("LLM network error for model=%s: %s", self.model, e)
            raise LLMAPIError(f"网络错误: {e}", status=0)
        except LLMAPIError:
            raise
        except Exception as e:
            logger.error("LLM unexpected error for model=%s: %s", self.model, e)
            raise LLMAPIError(f"未知错误: {e}", status=0)

    # ── helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _format_policy(policy: dict) -> str:
        lines = []
        allowed = policy.get("allowed_actions", [])
        forbidden = policy.get("forbidden_actions", [])
        lines.append(f"  允许操作: {', '.join(allowed) if allowed else '(全部)'}")
        lines.append(f"  禁止操作: {', '.join(forbidden) if forbidden else '(无)'}")
        lines.append(f"  最大爆炸半径: {policy.get('max_blast_radius', 'single-deployment')}")
        lines.append(f"  变更窗口: {'是' if policy.get('change_window') else '否'}")
        lines.append(f"  需要审批的操作: {', '.join(policy.get('approval_required', []))}")
        lines.append(f"  尽量 dry-run: {'是' if policy.get('dry_run_preferred') else '否'}")
        return "\n".join(lines)

    @staticmethod
    def _format_context(ctx: dict) -> str:
        return "\n".join(f"  {k}: {v}" for k, v in ctx.items())

    @staticmethod
    def _redact_url(url: str) -> str:
        # mask any query param that looks like a key
        return re.sub(r"(api_key|key|token)=[^&]+", r"\1=***", url)


class LLMAPIError(Exception):
    """LLM API 调用失败（可安全展示给用户）。"""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status
