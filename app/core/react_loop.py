"""
ReAct Loop 引擎 —— Think → Act → Observe → Reflect 自主诊断循环。

v0.4.0: 集成 MCP function calling。
  - LLM 通过原生 function_call 调用工具（不再需要文本正则解析 ACTION）
  - 终端状态 DECISION (RESOLVED / ESCALATE) 保留文本解析
  - 消息历史使用 OpenAI function calling 格式（role: assistant + tool_calls / role: tool）

通过 async generator 产出 SSE 事件，前端实时展示每轮迭代的推理过程。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import AsyncGenerator, Optional

from app.config import EXECUTION_ENABLED
from app.core.executor import (
    generate_result_event,
    generate_start_event,
    generate_post_check,
    truncate_output,
)
from app.core.observation import build_observation
from app.core.policy import Policy
from app.core.react_parser import parse_react_output, ReactOutput
from app.core.react_prompt import REACT_SYSTEM_PROMPT, build_react_observation
from app.core.sections import parse_sections, parse_steps, fill_placeholders
from app.core.tools import get_tools_for_llm, execute_tool

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════════════════════
# SSE Event types
# ═══════════════════════════════════════════════════════════════════════════════

def _sse(event: str, data: dict, id: int | None = None) -> str:
    """格式化为 SSE 消息。"""
    lines = [f"event: {event}"]
    if id is not None:
        lines.append(f"id: {id}")
    lines.append(f"data: {json.dumps(data, ensure_ascii=False)}")
    lines.append("")
    return "\n".join(lines)


def _now_ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ═══════════════════════════════════════════════════════════════════════════════
# ReAct Loop Context
# ═══════════════════════════════════════════════════════════════════════════════

class ReactLoopContext:
    """ReAct 循环的运行时上下文 —— 封装所有可变状态。"""

    def __init__(
        self,
        session_id: str,
        provider,
        policy: Policy,
        context: dict,
        max_iterations: int = 10,
        auto_approve_read: bool = True,
    ):
        self.session_id = session_id
        self.provider = provider
        self.policy = policy
        self.context = context
        self.max_iterations = max_iterations
        self.auto_approve_read = auto_approve_read
        self.iteration = 0
        self.trace: list[dict] = []
        self.messages: list[dict] = []
        self.resolved = False
        self.escalated = False
        self.final_report: dict | None = None


# ═══════════════════════════════════════════════════════════════════════════════
# ReAct Loop
# ═══════════════════════════════════════════════════════════════════════════════

async def react_loop(
    ctx: ReactLoopContext,
    alert_message: str,
    db_session,  # AsyncSession for persistence
) -> AsyncGenerator[str, None]:
    """ReAct 自主诊断循环 —— async generator 产出 SSE 事件。

    v0.4.0: LLM 通过 function calling 调用工具。
    """

    # 获取工具列表
    tools = get_tools_for_llm()

    # 初始化消息历史
    ctx.messages = [
        {"role": "system", "content": REACT_SYSTEM_PROMPT},
        {"role": "user", "content": _build_initial_user_message(alert_message, ctx.context)},
    ]

    # 发送循环开始事件
    yield _sse("loop_start", {
        "session_id": ctx.session_id,
        "max_iterations": ctx.max_iterations,
        "auto_approve_read": ctx.auto_approve_read,
        "tools": [t["function"]["name"] for t in tools],
        "ts": _now_ts(),
    })

    while ctx.iteration < ctx.max_iterations:
        ctx.iteration += 1
        iteration_id = ctx.iteration

        yield _sse("iteration_start", {
            "iteration": iteration_id,
            "ts": _now_ts(),
        })

        # ── THINK ──
        yield _sse("phase", {"iteration": iteration_id, "phase": "think", "ts": _now_ts()})

        try:
            response = await ctx.provider.generate_react(
                messages=ctx.messages,
                policy=ctx.policy.to_dict(),
                context=ctx.context,
                react_system_prompt=REACT_SYSTEM_PROMPT,
                tools=tools,
            )
        except Exception as e:
            logger.error("ReAct LLM call failed at iteration %d: %s", iteration_id, e)
            yield _sse("error", {
                "iteration": iteration_id,
                "message": f"LLM 调用失败: {e}",
                "ts": _now_ts(),
            })
            if ctx.iteration < 2:
                yield _sse("loop_end", {
                    "decision": "error",
                    "message": f"LLM 调用失败且无法恢复: {e}",
                    "ts": _now_ts(),
                })
                return
            ctx.escalated = True
            yield _sse("escalation", {
                "iteration": iteration_id,
                "reason": f"LLM 调用失败: {e}",
                "action_needed": "请检查 LLM 配置或切换 provider 后重试",
                "risk": "low",
                "ts": _now_ts(),
            })
            break

        # 提取文本内容（THOUGHT / DECISION）
        content = response.content or ""

        yield _sse("thought", {
            "iteration": iteration_id,
            "reasoning": content,
            "ts": _now_ts(),
        })

        # ── 处理 function calls（工具调用）──
        if response.has_tool_calls:
            # 执行所有 tool calls（Strategy A: 全部只读工具）
            for tool_call in response.tool_calls:
                tool_name = tool_call["function"]["name"]
                tool_id = tool_call.get("id", f"call_{iteration_id}")

                # 解析参数
                try:
                    tool_args = json.loads(tool_call["function"]["arguments"])
                except json.JSONDecodeError as e:
                    logger.warning("Failed to parse tool arguments: %s", e)
                    yield _sse("error", {
                        "iteration": iteration_id,
                        "message": f"工具参数解析失败: {e}",
                        "raw_args": tool_call["function"]["arguments"][:300],
                        "ts": _now_ts(),
                    })
                    continue

                # 构建兼容旧格式的 action dict（用于 observation / trace / SSE）
                action_dict = _tool_call_to_action(tool_name, tool_args)

                # ── 策略校验 ──
                step_dict = {
                    "step_number": iteration_id,
                    "type": "read",  # Strategy A: 所有工具均为只读
                    "tool": tool_name,
                    "risk": "low",
                    "scope": tool_args.get("command", tool_args.get("query", "")),
                    "cmd": tool_args.get("command", ""),
                    "query": tool_args.get("query", ""),
                    "success_criteria": "",
                    "requires_approval": False,
                    "rollback": "none",
                }

                is_valid, block_reason = ctx.policy.validate_step(step_dict)

                if not is_valid:
                    yield _sse("action_blocked", {
                        "iteration": iteration_id,
                        "tool": tool_name,
                        "args": tool_args,
                        "reason": block_reason,
                        "ts": _now_ts(),
                    })
                    ctx.messages.append({
                        "role": "assistant",
                        "content": content,
                        "tool_calls": [tool_call],
                    })
                    ctx.messages.append({
                        "role": "tool",
                        "tool_call_id": tool_id,
                        "content": f"[观察] 操作被策略引擎阻断: {block_reason}。请尝试替代方案或 ESCALATE。",
                    })
                    _save_trace_entry(ctx, iteration_id, action_dict, exit_code=None,
                                      stdout="", stderr=block_reason, decision="blocked",
                                      thought=content)
                    continue

                # ── ACT ──
                yield _sse("phase", {"iteration": iteration_id, "phase": "act", "ts": _now_ts()})
                yield _sse("action", {
                    "iteration": iteration_id,
                    "tool": tool_name,
                    "args": tool_args,
                    "ts": _now_ts(),
                })

                start_evt = generate_start_event(step_dict)
                yield _sse("step_start", start_evt)

                if EXECUTION_ENABLED:
                    exec_result = await execute_tool(tool_name, tool_args)
                else:
                    exec_result = {
                        "exit_code": -1,
                        "stdout": "",
                        "stderr": "EXECUTION_ENABLED=false，无法执行",
                        "error": "EXECUTION_ENABLED=false",
                        "summary": {},
                    }

                exit_code = exec_result.get("exit_code", -1)
                stdout = exec_result.get("stdout", "")
                stderr = exec_result.get("stderr", "")
                error = exec_result.get("error", "")
                summary = exec_result.get("summary", {})

                # ── OBSERVE ──
                yield _sse("phase", {"iteration": iteration_id, "phase": "observe", "ts": _now_ts()})

                observation_text = build_observation(action_dict, exec_result)
                observations_list = _extract_observations_list(action_dict, exec_result)

                result_evt = generate_result_event(
                    step_dict,
                    exit_code=exit_code,
                    stdout=stdout,
                    stderr=stderr,
                    observations=observations_list,
                    next_action="continue" if exit_code == 0 else "need_human",
                )
                yield _sse("step_result", result_evt)

                yield _sse("observation", {
                    "iteration": iteration_id,
                    "exit_code": exit_code,
                    "stdout_snippet": truncate_output(stdout)[:800],
                    "stderr_snippet": truncate_output(stderr)[:300],
                    "summary": summary,
                    "formatted": observation_text,
                    "ts": _now_ts(),
                })

                post_check = generate_post_check(
                    step_dict,
                    checks=[{"name": "exit_code", "ok": exit_code == 0}],
                    decision="continue" if exit_code == 0 else "need_human",
                )
                yield _sse("post_check", post_check)

                # ── 消息历史累积（function calling 格式）──
                ctx.messages.append({
                    "role": "assistant",
                    "content": content,
                    "tool_calls": [tool_call],
                })
                ctx.messages.append({
                    "role": "tool",
                    "tool_call_id": tool_id,
                    "content": build_react_observation(action_dict, exec_result),
                })

                _save_trace_entry(ctx, iteration_id, action_dict, exit_code=exit_code,
                                  stdout=stdout, stderr=stderr, decision="continue",
                                  thought=content)

            yield _sse("iteration_end", {
                "iteration": iteration_id,
                "decision": "continue",
                "ts": _now_ts(),
            })
            continue

        # ── 无 tool calls → 检查终端状态（DECISION 文本解析）──
        parsed = parse_react_output(content)

        # ── RESOLVED ──
        if parsed.is_terminal and parsed.is_resolved:
            ctx.resolved = True
            yield _sse("phase", {"iteration": iteration_id, "phase": "resolved", "ts": _now_ts()})

            final_report_text = parsed.decision.final_report
            sections = parse_sections(final_report_text)
            h_text = sections.get("H", "")
            final_steps = parse_steps(h_text)

            ctx.final_report = {
                "full_response": final_report_text,
                "sections": sections,
                "steps": final_steps,
            }

            yield _sse("resolved", {
                "iteration": iteration_id,
                "confidence": parsed.decision.confidence,
                "sections": sections,
                "steps": [
                    {
                        "step_number": s["step_number"],
                        "type": s["type"],
                        "tool": s["tool"],
                        "risk": s["risk"],
                        "cmd": s.get("cmd"),
                        "query": s.get("query"),
                        "success_criteria": s.get("success_criteria", ""),
                        "requires_approval": s.get("requires_approval", True),
                        "rollback": s.get("rollback", "none"),
                    }
                    for s in final_steps
                ],
                "ts": _now_ts(),
            })

            _save_trace_entry(ctx, iteration_id, None, exit_code=None,
                              stdout="", stderr="", decision="resolved",
                              thought=content)

            yield _sse("loop_end", {
                "decision": "resolved",
                "total_iterations": ctx.iteration,
                "ts": _now_ts(),
            })
            return

        # ── ESCALATE ──
        if parsed.is_terminal and parsed.is_escalated:
            ctx.escalated = True
            yield _sse("escalation", {
                "iteration": iteration_id,
                "reason": parsed.decision.reason,
                "action_needed": parsed.decision.action_needed,
                "risk": parsed.decision.risk,
                "ts": _now_ts(),
            })

            _save_trace_entry(ctx, iteration_id, None, exit_code=None,
                              stdout="", stderr="", decision="escalate",
                              thought=content)

            yield _sse("loop_end", {
                "decision": "escalated",
                "total_iterations": ctx.iteration,
                "message": parsed.decision.reason,
                "ts": _now_ts(),
            })
            return

        # ── 既无 tool_calls 也无 DECISION → 异常，跳过 ──
        logger.warning("ReAct iteration %d: no tool_calls and no DECISION. content=%s",
                       iteration_id, content[:300])
        yield _sse("error", {
            "iteration": iteration_id,
            "message": "LLM 未输出有效的函数调用或 DECISION，跳过本轮",
            "raw_preview": content[:300],
            "ts": _now_ts(),
        })
        # 将空响应作为 assistant 消息加入历史，避免 LLM 无限重复
        ctx.messages.append({
            "role": "assistant",
            "content": content or "(empty response)",
        })
        continue

    # ── 循环结束但未 resolved/escalated → 超限 escalation ──
    if not ctx.resolved and not ctx.escalated:
        yield _sse("escalation", {
            "iteration": ctx.iteration,
            "reason": f"已达到最大迭代次数 ({ctx.max_iterations})，自动升级到人工处理",
            "action_needed": "请人工干预或增加 max_iterations 后重试",
            "risk": "low",
            "ts": _now_ts(),
        })
        yield _sse("loop_end", {
            "decision": "max_iterations",
            "total_iterations": ctx.iteration,
            "message": f"达到最大迭代次数限制 ({ctx.max_iterations})",
            "ts": _now_ts(),
        })


# ═══════════════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════════════

def _build_initial_user_message(alert: str, context: dict) -> str:
    """构建 ReAct 循环的初始用户消息。"""
    parts = [f"[用户告警]\n{alert}"]
    if context.get("namespace"):
        parts.append(f"namespace: {context['namespace']}")
    if context.get("environment"):
        parts.append(f"environment: {context['environment']}")
    if context.get("ingress_ns"):
        parts.append(f"ingress_ns: {context['ingress_ns']}")

    parts.append("\n请开始自主诊断。使用可用的函数调用工具进行调查。")
    return "\n".join(parts)


def _tool_call_to_action(tool_name: str, args: dict) -> dict:
    """将 function call 转换为兼容旧格式的 action dict。

    用于 observation 构建和 trace 记录。
    """
    # 规范化 tool_name → 旧格式 tool 名
    tool_map = {
        "kubectl_execute": "kubectl",
        "prometheus_query": "promql",
        "loki_query": "logql",
    }
    old_tool = tool_map.get(tool_name, tool_name)

    return {
        "tool": old_tool,
        "type": "read",
        "risk": "low",
        "cmd": args.get("command", ""),
        "query": args.get("query", ""),
        "scope": args.get("command", args.get("query", "")),
    }


def _extract_observations_list(action: dict, result: dict) -> list[str]:
    """从执行结果中提取关键观察列表。"""
    obs = []
    exit_code = result.get("exit_code", -1)
    error = result.get("error", "")
    summary = result.get("summary", {})

    if error and exit_code != 0:
        obs.append(f"执行异常: {error}")
    elif exit_code == 0:
        tool = action.get("tool", "")
        if tool == "kubectl":
            stdout = result.get("stdout", "")
            if "CrashLoopBackOff" in stdout:
                obs.append("发现 CrashLoopBackOff 状态")
            if "OOMKilled" in stdout:
                obs.append("发现 OOMKilled 事件")
            if "ImagePullBackOff" in stdout:
                obs.append("发现镜像拉取失败")
            if "Pending" in stdout:
                obs.append("发现 Pending Pod")
            if "Running" in stdout:
                obs.append("Pod 处于 Running 状态")
            if not obs:
                obs.append("kubectl 执行成功")
        elif tool == "promql":
            series = summary.get("series_count", 0)
            obs.append(f"PromQL 返回 {series} 条时间序列")
        elif tool == "logql":
            entries = summary.get("total_entries", 0)
            obs.append(f"LogQL 返回 {entries} 条日志")
            keywords = summary.get("top_error_keywords", [])
            if keywords:
                obs.append(f"高频错误: {', '.join(k['keyword'] for k in keywords[:3])}")
        else:
            obs.append("执行成功")
    else:
        obs.append(f"命令返回非零退出码: {exit_code}")

    return obs


def _save_trace_entry(
    ctx: ReactLoopContext,
    iteration: int,
    action: dict | None,
    exit_code: int | None,
    stdout: str,
    stderr: str,
    decision: str,
    thought: str = "",
):
    """将单次迭代记录追加到 trace 列表中。"""
    entry = {
        "iteration": iteration,
        "thought": thought[:500],  # 截断推理文本
        "action": action,
        "exit_code": exit_code,
        "stdout_snippet": truncate_output(stdout)[:500],
        "stderr_snippet": truncate_output(stderr)[:200],
        "observation_summary": "",
        "decision": decision,
        "ts": _now_ts(),
    }
    ctx.trace.append(entry)
