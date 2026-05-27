"""
步骤执行器 —— 验证步骤是否满足策略，生成执行计划和 JSON Lines 事件。

当 EXECUTION_ENABLED=true 时，支持真实执行：
  - KubectlExecutor: asyncio subprocess（参数数组，防 shell 注入）
  - PrometheusExecutor: HTTP API（/api/v1/query 与 /api/v1/query_range）
  - LokiExecutor: HTTP API（/loki/api/v1/query_range）

SYSTEM_PROMPT 第 9 节格式：
  {"event":"step_start","step":1,"ts":"<UTC>","tool":"kubectl","type":"read","cmd":"...","ticket":"..."}
  {"event":"step_result","step":1,"ts":"<UTC>","exit_code":0,"stdout_snippet":"...","stderr_snippet":"","observations":["..."],"next":"continue|need_human|rollback|stop"}
  {"event":"post_check","step":1,"ts":"<UTC>","checks":[{"name":"...","ok":true}],"decision":"continue|rollback|stop"}
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from app.config import (
    COMMAND_TIMEOUT_SEC,
    KUBECONFIG,
    LOKI_BASE_URL,
    OUTPUT_MAX_BYTES,
    PROMETHEUS_BASE_URL,
)
from app.core.policy import Policy

logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════════════════════════
# 辅助函数
# ═══════════════════════════════════════════════════════════════════════════════


def truncate_output(text: str, max_bytes: int = OUTPUT_MAX_BYTES) -> str:
    """截断文本，保留头尾各一半。"""
    if not text:
        return ""
    b = text.encode("utf-8", errors="replace")
    if len(b) <= max_bytes:
        return text
    half = max_bytes // 2
    head = b[:half].decode("utf-8", errors="replace")
    tail = b[-half:].decode("utf-8", errors="replace")
    omitted = len(b) - max_bytes
    return f"{head}\n...[truncated {omitted} bytes]...\n{tail}"


def _extract_error_keywords(text: str, top_n: int = 10) -> list[dict]:
    """从日志文本中提取常见错误关键词及出现次数。"""
    keywords = [
        "error", "Error", "ERROR",
        "timeout", "Timeout", "timed out",
        "connect", "refused", "failed", "failure",
        "unavailable", "crash", "OOM", "killed",
        "panic", "fatal", "exception", "traceback",
        "503", "502", "504", "500",
        "no live upstream", "upstream timed out",
    ]
    counts = {}
    for kw in keywords:
        c = text.count(kw)
        if c > 0:
            counts[kw] = c
    sorted_kw = sorted(counts.items(), key=lambda x: x[1], reverse=True)
    return [{"keyword": kw, "count": cnt} for kw, cnt in sorted_kw[:top_n]]


def _now_ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ═══════════════════════════════════════════════════════════════════════════════
# Kubectl 执行器
# ═══════════════════════════════════════════════════════════════════════════════


class KubectlExecutor:
    """通过 asyncio subprocess 执行 kubectl 命令（参数数组，防 shell 注入）。"""

    def __init__(self, kubeconfig: str = "", timeout_sec: int = COMMAND_TIMEOUT_SEC):
        self.kubeconfig = kubeconfig or KUBECONFIG
        self.timeout_sec = timeout_sec

    def _build_args(self, cmd: str) -> list[str]:
        """将 cmd 字符串解析为安全参数数组。"""
        try:
            args = shlex.split(cmd, posix=True)
        except ValueError:
            args = cmd.split()
        if not args:
            return []
        if self.kubeconfig:
            # 在 kubectl 后面插入 --kubeconfig
            if args[0] == "kubectl":
                args.insert(1, "--kubeconfig")
                args.insert(2, self.kubeconfig)
        return args

    async def execute(self, cmd: str) -> dict:
        """执行 kubectl 命令，返回 {exit_code, stdout, stderr, error}。"""
        if not cmd or not cmd.strip():
            return {"exit_code": -1, "stdout": "", "stderr": "empty command", "error": "empty command"}

        args = self._build_args(cmd.strip())
        if not args:
            return {"exit_code": -1, "stdout": "", "stderr": "unable to parse command", "error": "unable to parse command"}

        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(), timeout=self.timeout_sec
            )
            stdout = truncate_output(stdout_bytes.decode("utf-8", errors="replace"))
            stderr = truncate_output(stderr_bytes.decode("utf-8", errors="replace"))

            return {
                "exit_code": proc.returncode or 0,
                "stdout": stdout,
                "stderr": stderr,
                "error": stderr if proc.returncode and proc.returncode != 0 else "",
            }
        except asyncio.TimeoutError:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"timeout after {self.timeout_sec}s",
                "error": f"timeout after {self.timeout_sec}s",
            }
        except FileNotFoundError:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": "kubectl not found in PATH",
                "error": "kubectl not found in PATH",
            }
        except Exception as e:
            return {"exit_code": -1, "stdout": "", "stderr": str(e), "error": str(e)}


# ═══════════════════════════════════════════════════════════════════════════════
# Prometheus 执行器
# ═══════════════════════════════════════════════════════════════════════════════


class PrometheusExecutor:
    """通过 HTTP API 查询 Prometheus。"""

    def __init__(self, base_url: str = "", timeout_sec: int = COMMAND_TIMEOUT_SEC):
        self.base_url = (base_url or PROMETHEUS_BASE_URL).rstrip("/")
        self.timeout_sec = timeout_sec

    def _summarize_result(self, data: dict) -> dict:
        """从 Prometheus 响应中提取摘要。"""
        result_type = data.get("resultType", "")
        result = data.get("result", [])
        summary: dict = {"resultType": result_type, "series_count": 0, "top_values": []}
        if result_type == "vector":
            summary["series_count"] = len(result)
            for item in result[:5]:
                summary["top_values"].append({
                    "metric": item.get("metric", {}),
                    "value": item.get("value", []),
                })
        elif result_type == "matrix":
            summary["series_count"] = len(result)
            for item in result[:3]:
                vals = item.get("values", [])
                summary["top_values"].append({
                    "metric": item.get("metric", {}),
                    "datapoints": len(vals),
                    "last": vals[-1] if vals else None,
                })
        return summary

    async def execute(self, query: str, time_range: str = "15m", step: str = "30s") -> dict:
        """执行 PromQL 查询。"""
        if not self.base_url:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": "PROMETHEUS_BASE_URL not configured",
                "error": "PROMETHEUS_BASE_URL not configured. Set PROMETHEUS_BASE_URL env var (e.g. http://localhost:9090).",
                "summary": {},
            }

        # 判断 query 是否包含 range selector [<duration>]，决定用 instant 还是 range
        has_range_selector = bool(re.search(r"\[\d+[smhd]\)", query))
        if has_range_selector:
            endpoint = f"{self.base_url}/api/v1/query"
            params = {"query": query}
        else:
            endpoint = f"{self.base_url}/api/v1/query_range"
            end = datetime.now(timezone.utc)
            try:
                delta = _parse_time_range(time_range)
            except ValueError:
                delta = timedelta(minutes=15)
            start = end - delta
            try:
                step_sec = int(step.rstrip("s"))
            except ValueError:
                step_sec = 30
            params = {
                "query": query,
                "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "step": f"{step_sec}s",
            }

        try:
            async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
                resp = await client.get(endpoint, params=params)
                resp.raise_for_status()
                body = resp.json()

            status = body.get("status", "")
            if status != "success":
                return {
                    "exit_code": 1,
                    "stdout": json.dumps(body, ensure_ascii=False),
                    "stderr": body.get("error", "unknown error"),
                    "error": body.get("error", "unknown error"),
                    "summary": {},
                }

            data = body.get("data", {})
            raw_json = json.dumps(body, ensure_ascii=False)
            return {
                "exit_code": 0,
                "stdout": truncate_output(raw_json),
                "stderr": "",
                "error": "",
                "summary": self._summarize_result(data),
                "raw": raw_json,
            }
        except httpx.ConnectError as e:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"Cannot connect to Prometheus at {self.base_url}: {e}",
                "error": f"Cannot connect to Prometheus at {self.base_url}",
                "summary": {},
            }
        except httpx.TimeoutException:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"Prometheus query timeout after {self.timeout_sec}s",
                "error": f"Prometheus query timeout after {self.timeout_sec}s",
                "summary": {},
            }
        except Exception as e:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": str(e),
                "error": str(e),
                "summary": {},
            }


# ═══════════════════════════════════════════════════════════════════════════════
# Loki 执行器
# ═══════════════════════════════════════════════════════════════════════════════


class LokiExecutor:
    """通过 HTTP API 查询 Loki。"""

    def __init__(self, base_url: str = "", timeout_sec: int = COMMAND_TIMEOUT_SEC):
        self.base_url = (base_url or LOKI_BASE_URL).rstrip("/")
        self.timeout_sec = timeout_sec

    async def execute(self, query: str, limit: int = 200, time_range: str = "15m") -> dict:
        """执行 LogQL 查询。"""
        if not self.base_url:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": "LOKI_BASE_URL not configured",
                "error": "LOKI_BASE_URL not configured. Set LOKI_BASE_URL env var (e.g. http://localhost:3100).",
                "summary": {},
            }

        end = datetime.now(timezone.utc)
        try:
            delta = _parse_time_range(time_range)
        except ValueError:
            delta = timedelta(minutes=15)
        start = end - delta

        params = {
            "query": query,
            "start": str(int(start.timestamp() * 1_000_000_000)),
            "end": str(int(end.timestamp() * 1_000_000_000)),
            "limit": str(limit),
            "direction": "backward",
        }

        try:
            async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
                resp = await client.get(
                    f"{self.base_url}/loki/api/v1/query_range",
                    params=params,
                )
                resp.raise_for_status()
                body = resp.json()

            status = body.get("status", "")
            if status != "success":
                return {
                    "exit_code": 1,
                    "stdout": json.dumps(body, ensure_ascii=False),
                    "stderr": body.get("error", "unknown error"),
                    "error": body.get("error", "unknown error"),
                    "summary": {},
                }

            data = body.get("data", {})
            streams = data.get("result", [])
            total_entries = 0
            all_lines = []
            for stream in streams:
                values = stream.get("values", [])
                total_entries += len(values)
                for v in values:
                    if len(v) >= 2:
                        all_lines.append(v[1])

            combined = "\n".join(all_lines)
            summary = {
                "streams": len(streams),
                "total_entries": total_entries,
                "top_error_keywords": _extract_error_keywords(combined),
            }

            return {
                "exit_code": 0,
                "stdout": truncate_output(combined),
                "stderr": "",
                "error": "",
                "summary": summary,
                "raw": json.dumps(body, ensure_ascii=False),
            }
        except httpx.ConnectError as e:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"Cannot connect to Loki at {self.base_url}: {e}",
                "error": f"Cannot connect to Loki at {self.base_url}",
                "summary": {},
            }
        except httpx.TimeoutException:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": f"Loki query timeout after {self.timeout_sec}s",
                "error": f"Loki query timeout after {self.timeout_sec}s",
                "summary": {},
            }
        except Exception as e:
            return {
                "exit_code": -1,
                "stdout": "",
                "stderr": str(e),
                "error": str(e),
                "summary": {},
            }


# ═══════════════════════════════════════════════════════════════════════════════
# 分发函数
# ═══════════════════════════════════════════════════════════════════════════════


async def execute_step(step: dict, timeout_override: int | None = None) -> dict:
    """根据 step.tool 分发到对应执行器并返回统一结果 dict。

    step 字段: {step_number, type, tool, cmd, query, ...}
    返回: {exit_code, stdout, stderr, error, summary}
    """
    tool = (step.get("tool") or "").lower()
    timeout_sec = timeout_override or COMMAND_TIMEOUT_SEC

    if tool == "kubectl":
        cmd = step.get("cmd", "")
        executor = KubectlExecutor(timeout_sec=timeout_sec)
        return await executor.execute(cmd)

    elif tool == "promql":
        query = step.get("query", "")
        executor = PrometheusExecutor(timeout_sec=timeout_sec)
        return await executor.execute(query)

    elif tool == "logql":
        query = step.get("query", "")
        executor = LokiExecutor(timeout_sec=timeout_sec)
        return await executor.execute(query)

    else:
        return {
            "exit_code": -1,
            "stdout": "",
            "stderr": f"Unknown tool: {tool}",
            "error": f"Unknown tool: {tool}",
            "summary": {},
        }


# ═══════════════════════════════════════════════════════════════════════════════
# 时间范围解析
# ═══════════════════════════════════════════════════════════════════════════════


def _parse_time_range(time_range: str) -> timedelta:
    """解析 15m / 1h / 30s 为 timedelta。"""
    match = re.match(r"^(\d+)\s*(s|m|h|d)$", time_range.strip())
    if not match:
        raise ValueError(f"Invalid time_range: {time_range}")
    value = int(match.group(1))
    unit = match.group(2)
    multipliers = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    return timedelta(seconds=value * multipliers[unit])


# ═══════════════════════════════════════════════════════════════════════════════
# 策略校验与计划构建（保留原有逻辑）
# ═══════════════════════════════════════════════════════════════════════════════


def validate_and_build_plan(
    steps: list[dict],
    policy: Policy,
    ticket: str = "",
    dry_run_override: bool | None = None,
) -> tuple[list[dict], list[dict]]:
    """对每个 step 做策略校验，返回 (validated_steps, execution_plan)。"""
    validated = []
    plan = []

    for step in steps:
        step_number = step.get("step_number", 0)
        is_valid, reason = policy.validate_step(step)

        if not is_valid:
            validated.append({
                **step,
                "status": "blocked",
                "block_reason": reason,
            })
            plan.append({
                "step": step_number,
                "status": "blocked",
                "reason": reason,
            })
            continue

        validated.append({**step, "status": "approved"})
        plan.append({
            "step": step_number,
            "status": "pending_execution",
            "type": step.get("type"),
            "tool": step.get("tool"),
            "risk": step.get("risk"),
            "scope": step.get("scope"),
            "cmd": step.get("cmd"),
            "query": step.get("query"),
            "success_criteria": step.get("success_criteria"),
            "rollback": step.get("rollback"),
        })

    return validated, plan


def generate_start_event(
    step: dict,
    ticket: str = "",
    ts: str | None = None,
) -> dict:
    """生成 step_start JSON Lines 事件。"""
    if ts is None:
        ts = _now_ts()
    return {
        "event": "step_start",
        "step": step.get("step_number", step.get("step", "?")),
        "ts": ts,
        "tool": step.get("tool", ""),
        "type": step.get("type", ""),
        "cmd": step.get("cmd", "") or step.get("query", ""),
        "ticket": ticket,
    }


def generate_result_event(
    step: dict,
    exit_code: int = 0,
    stdout: str = "",
    stderr: str = "",
    observations: list[str] | None = None,
    next_action: str = "continue",
    ts: str | None = None,
) -> dict:
    """生成 step_result JSON Lines 事件。"""
    if ts is None:
        ts = _now_ts()
    stdout_snippet = stdout[:500] if stdout else ""
    stderr_snippet = stderr[:200] if stderr else ""
    return {
        "event": "step_result",
        "step": step.get("step_number", step.get("step", "?")),
        "ts": ts,
        "exit_code": exit_code,
        "stdout_snippet": stdout_snippet,
        "stderr_snippet": stderr_snippet,
        "observations": observations or [],
        "next": next_action,
    }


def generate_post_check(
    step: dict,
    checks: list[dict] | None = None,
    decision: str = "continue",
    ts: str | None = None,
) -> dict:
    """生成 post_check JSON Lines 事件。"""
    if ts is None:
        ts = _now_ts()
    return {
        "event": "post_check",
        "step": step.get("step_number", step.get("step", "?")),
        "ts": ts,
        "checks": checks or [],
        "decision": decision,
    }


def build_execution_manifest(
    approved_steps: list[dict],
    ticket: str = "",
) -> str:
    """构建"待人工执行清单"文本（当无法自动执行时）。"""
    lines = ["=" * 60]
    lines.append("待人工执行清单 (Execution Manifest)")
    if ticket:
        lines.append(f"Ticket: {ticket}")
    lines.append(f"生成时间: {_now_ts()}")
    lines.append("=" * 60)
    lines.append("")
    lines.append("以下命令需在集群环境手动执行，并将输出粘贴回系统。")
    lines.append("支持 Windows PowerShell / Git Bash / WSL / Linux / macOS 终端。")
    lines.append("PowerShell 中 curl 请使用 curl.exe（而非 Invoke-WebRequest 别名）。")
    lines.append("请使用 POST /v1/tool_result 逐步骤回传结果。")
    lines.append("")

    for i, step in enumerate(approved_steps, 1):
        lines.append(f"--- Step {step.get('step_number', i)} ---")
        lines.append(f"  类型: {step.get('type', '?')}")
        lines.append(f"  工具: {step.get('tool', '?')}")
        lines.append(f"  风险: {step.get('risk', '?')}")
        lines.append(f"  范围: {step.get('scope', '?')}")

        if step.get("cmd"):
            lines.append(f"  命令: {step['cmd']}")
        if step.get("query"):
            lines.append(f"  查询: {step['query']}")

        lines.append(f"  成功标准: {step.get('success_criteria', '?')}")
        lines.append(f"  回退方案: {step.get('rollback', 'none')}")
        lines.append(f"  审批状态: {step.get('status', 'pending')}")
        lines.append("")

    lines.append("=" * 60)
    lines.append("请将执行输出通过 POST /v1/tool_result 回传，")
    lines.append("收到后将驱动下一轮诊断。")
    lines.append("=" * 60)

    return "\n".join(lines)
