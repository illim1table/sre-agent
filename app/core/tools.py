"""
MCP Tool Registry — 工具定义、注册与执行分发。

Strategy A (粗粒度): 每个数据源一个 tool，参数为原始 command/query 字符串。
LLM 通过 OpenAI function calling 原生调用，无需文本正则解析。

工具列表:
  - kubectl_execute:  执行只读 kubectl 命令
  - prometheus_query: 执行 PromQL 即时/范围查询
  - loki_query:       执行 LogQL 日志查询

新增数据源只需: 定义 Tool schema + 实现 async executor + 注册到 TOOL_REGISTRY。
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from app.core.executor import KubectlExecutor, PrometheusExecutor, LokiExecutor

logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════════════════════════
# Tool Definitions (OpenAI function calling format)
# ═══════════════════════════════════════════════════════════════════════════════

KUBECTL_EXECUTE_TOOL: dict = {
    "type": "function",
    "function": {
        "name": "kubectl_execute",
        "description": (
            "执行只读 kubectl 命令以检查 Kubernetes 集群状态。"
            "支持 get / describe / logs / top / rollout history / events 等只读子命令。"
            "禁止执行 delete / patch / edit / apply / scale / rollout restart / rollout undo 等写操作。"
            "常用示例: get pods -n <ns>, describe pod <name> -n <ns>, "
            "logs <pod> -n <ns> --tail=100, get events -n <ns>, "
            "get deploy,svc,endpoints -n <ns>, top pods -n <ns>"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": (
                        "完整的 kubectl 命令（不含 'kubectl' 前缀），如 'get pods -n sre-demo'。"
                        "仅支持只读操作。需要 namespace 时请在命令中明确指定 -n <namespace>。"
                    ),
                },
            },
            "required": ["command"],
        },
    },
}

PROMETHEUS_QUERY_TOOL: dict = {
    "type": "function",
    "function": {
        "name": "prometheus_query",
        "description": (
            "执行 PromQL 查询以获取集群监控指标。"
            "支持即时查询（instant query）和范围查询（range query）。"
            "若 PromQL 含 range selector（如 [5m]），自动使用即时查询；否则使用范围查询。"
            "常用指标: container_memory_usage_bytes, container_cpu_usage_seconds_total, "
            "kube_pod_container_status_restarts_total, nginx_ingress_controller_requests, "
            "node_cpu_seconds_total, node_memory_MemAvailable_bytes"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "PromQL 查询语句，如 'sum(rate(container_cpu_usage_seconds_total[5m])) by (pod)'",
                },
                "time_range": {
                    "type": "string",
                    "description": "范围查询的时间窗口（如 5m / 15m / 1h / 6h），仅当 query 不含 range selector 时生效。默认 15m",
                    "default": "15m",
                },
                "step": {
                    "type": "string",
                    "description": "范围查询的采样步长（如 30s / 1m），默认 30s",
                    "default": "30s",
                },
            },
            "required": ["query"],
        },
    },
}

LOKI_QUERY_TOOL: dict = {
    "type": "function",
    "function": {
        "name": "loki_query",
        "description": (
            "执行 LogQL 查询以搜索和分析集群日志。"
            "支持标签匹配、全文搜索、JSON 解析和管道操作。"
            "常用示例: {namespace=\"sre-demo\"} |= \"ERROR\", "
            "{namespace=\"ingress-nginx\"} |= \"upstream timed out\", "
            "{namespace=\"sre-demo\",app=\"myapp\"} | JSON | line_format \"{{.message}}\""
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "LogQL 查询语句，如 '{namespace=\"sre-demo\"} |= \"ERROR\"'",
                },
                "limit": {
                    "type": "integer",
                    "description": "返回的最大日志条数，默认 200",
                    "default": 200,
                },
                "time_range": {
                    "type": "string",
                    "description": "查询的时间窗口（如 5m / 15m / 1h），默认 15m",
                    "default": "15m",
                },
            },
            "required": ["query"],
        },
    },
}

# ═══════════════════════════════════════════════════════════════════════════════
# Tool Executors (wrapping existing executor classes)
# ═══════════════════════════════════════════════════════════════════════════════

async def _execute_kubectl(args: dict) -> dict:
    """执行 kubectl 命令，返回 {exit_code, stdout, stderr, error}。"""
    command = args.get("command", "")
    executor = KubectlExecutor()
    return await executor.execute(f"kubectl {command}")


async def _execute_prometheus(args: dict) -> dict:
    """执行 PromQL 查询，返回 {exit_code, stdout, stderr, error, summary}。"""
    executor = PrometheusExecutor()
    return await executor.execute(
        query=args.get("query", ""),
        time_range=args.get("time_range", "15m"),
        step=args.get("step", "30s"),
    )


async def _execute_loki(args: dict) -> dict:
    """执行 LogQL 查询，返回 {exit_code, stdout, stderr, error, summary}。"""
    executor = LokiExecutor()
    return await executor.execute(
        query=args.get("query", ""),
        limit=args.get("limit", 200),
        time_range=args.get("time_range", "15m"),
    )


# ═══════════════════════════════════════════════════════════════════════════════
# Registry
# ═══════════════════════════════════════════════════════════════════════════════

# tool name → async executor function
_TOOL_EXECUTORS: dict[str, Callable] = {
    "kubectl_execute": _execute_kubectl,
    "prometheus_query": _execute_prometheus,
    "loki_query": _execute_loki,
}

# All tool schemas for LLM function calling
_ALL_TOOLS: list[dict] = [
    KUBECTL_EXECUTE_TOOL,
    PROMETHEUS_QUERY_TOOL,
    LOKI_QUERY_TOOL,
]


def get_tools_for_llm() -> list[dict]:
    """返回用于 LLM function calling 的工具 schema 列表。"""
    return _ALL_TOOLS


async def execute_tool(name: str, args: dict) -> dict:
    """根据工具名和参数执行工具，返回统一结果 dict。

    Args:
        name: 工具名（如 "kubectl_execute"）
        args: 工具参数（如 {"command": "get pods -n default"}）

    Returns:
        {"exit_code": int, "stdout": str, "stderr": str, "error": str, "summary": dict}
    """
    executor = _TOOL_EXECUTORS.get(name)
    if not executor:
        logger.warning("Unknown tool requested: %s", name)
        return {
            "exit_code": -1,
            "stdout": "",
            "stderr": f"Unknown tool: {name}",
            "error": f"Unknown tool: {name}",
            "summary": {},
        }

    try:
        return await executor(args)
    except Exception as e:
        logger.error("Tool execution failed: name=%s error=%s", name, e)
        return {
            "exit_code": -1,
            "stdout": "",
            "stderr": str(e),
            "error": str(e),
            "summary": {},
        }


def get_tool_names() -> list[str]:
    """返回所有已注册的工具名列表。"""
    return list(_TOOL_EXECUTORS.keys())
