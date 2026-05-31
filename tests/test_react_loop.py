"""
test_react_loop.py — ReAct Loop 状态机集成测试 (第二层)。

v0.4.0: Mock provider 返回 LLMResponse (含 tool_calls)，适配 function calling。

Mock LLM provider 预设响应，验证 react_loop() 在各种场景下的:
  - SSE 事件序列完整性
  - 状态转换正确性 (Think → Act → Observe → Reflect)
  - 终端状态判断 (RESOLVED / ESCALATE / max_iterations / error)
  - 策略阻断反馈
  - 消息历史累积

运行: pytest tests/test_react_loop.py -v
前提: 不需要真实 K8s 集群、LLM API Key 或数据库。
"""

import json
import pytest
from unittest.mock import MagicMock, AsyncMock

from app.core.policy import Policy
from app.core.react_loop import ReactLoopContext, react_loop
from app.llm.base import LLMResponse


# ═══════════════════════════════════════════════════════════════════════════════
# Test Helpers
# ═══════════════════════════════════════════════════════════════════════════════


def _parse_sse_events(sse_chunks: list[str]) -> list[dict]:
    """将 SSE 字符串列表解析为 (event_type, data_dict) 列表。"""
    events = []
    current_event = None
    for chunk in sse_chunks:
        for line in chunk.split("\n"):
            line = line.strip()
            if line.startswith("event: "):
                current_event = line[7:]
            elif line.startswith("data: "):
                try:
                    data = json.loads(line[6:])
                except json.JSONDecodeError:
                    data = {"raw": line[6:]}
                events.append({"type": current_event, "data": data})
                current_event = None
    return events


def _find_events(parsed: list[dict], event_type: str) -> list[dict]:
    """筛选指定类型的事件。"""
    return [e for e in parsed if e["type"] == event_type]


def _find_first(parsed: list[dict], event_type: str) -> dict | None:
    """找到第一个指定类型的事件。"""
    matches = _find_events(parsed, event_type)
    return matches[0] if matches else None


class MockProvider:
    """可编程的 mock LLM provider —— 返回 LLMResponse 支持 function calling。"""

    def __init__(self, responses: list[LLMResponse] | None = None,
                 raise_on: int | None = None):
        """
        responses: 按调用顺序返回的 LLMResponse 列表
        raise_on: 第几次调用时抛异常 (1-indexed)，None 表示不抛
        """
        self.responses = responses or []
        self.raise_on = raise_on
        self.call_count = 0
        self.calls: list[dict] = []

    async def generate_react(
        self,
        messages: list[dict],
        policy: dict,
        context: dict,
        react_system_prompt: str,
        tools: list[dict] | None = None,
    ) -> LLMResponse:
        self.call_count += 1
        self.calls.append({
            "messages": list(messages),
            "policy": policy,
            "context": context,
            "tools": tools,
        })

        if self.raise_on and self.call_count == self.raise_on:
            raise RuntimeError("Mock LLM connection error")

        if self.call_count <= len(self.responses):
            return self.responses[self.call_count - 1]

        # 默认：返回 ESCALATE
        return LLMResponse.from_content("""THOUGHT:
No more mock responses configured.

DECISION: ESCALATE
REASON: No more mock responses
ACTION_NEEDED: Check test configuration
RISK: low""")


def _make_ctx(provider=None, policy=None, max_iterations=10, auto_approve_read=True):
    """构建 ReactLoopContext 的快捷工厂。"""
    return ReactLoopContext(
        session_id="test-session-001",
        provider=provider or MockProvider(),
        policy=policy or Policy(),
        context={"namespace": "default", "ingress_ns": "ingress-nginx"},
        max_iterations=max_iterations,
        auto_approve_read=auto_approve_read,
    )


async def _collect_events(ctx: ReactLoopContext, alert: str = "Pod crashloopbackoff in production") -> list[dict]:
    """运行 react_loop 并收集所有 SSE 事件，返回解析后的列表。"""
    chunks = []
    async for sse in react_loop(ctx, alert, MagicMock()):
        chunks.append(sse)
    return _parse_sse_events(chunks)


# ═══════════════════════════════════════════════════════════════════════════════
# Helpers for building LLMResponse
# ═══════════════════════════════════════════════════════════════════════════════

def _text(text: str) -> LLMResponse:
    """纯文本响应（用于 DECISION: RESOLVED / ESCALATE）。"""
    return LLMResponse.from_content(text)


def _tool_call(tool_name: str, args: dict, content: str = "", call_id: str = "call_test") -> LLMResponse:
    """构建含单个 tool_call 的 LLMResponse。"""
    return LLMResponse(
        content=content,
        tool_calls=[{
            "id": call_id,
            "type": "function",
            "function": {
                "name": tool_name,
                "arguments": json.dumps(args, ensure_ascii=False),
            },
        }],
    )


# ═══════════════════════════════════════════════════════════════════════════════
# 场景 A: 一轮 RESOLVED
# ═══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_one_round_resolved():
    """LLM 第一轮直接返回 DECISION: RESOLVED → 应产出 resolved 事件流。"""
    provider = MockProvider(responses=[_text("""THOUGHT:
根据告警信息分析，这是一个典型的 OOMKilled 场景。
诊断推理完整，证据充分。

DECISION: RESOLVED
CONFIDENCE: high

A. 事件摘要
Pod 因内存不足导致 OOMKilled。

B. 我需要的最少补充信息
无。

C. 立即止血建议
提高 memory limit 至 512Mi。

D. 证据采集计划
已完成。

E. 诊断决策树
内存不足路径。

F. 根因候选
1. memory limit 过低（确认）

G. 修复与改进
调整 memory limit。

H. 执行计划
[STEP 1] type=write tool=kubectl risk=low scope=default
  cmd: kubectl set resources deploy/myapp --limits=memory=512Mi
  requires_approval: true
  rollback: kubectl set resources deploy/myapp --limits=memory=128Mi""")])

    ctx = _make_ctx(provider=provider)
    events = await _collect_events(ctx)

    event_types = [e["type"] for e in events]
    assert "loop_start" in event_types
    assert "iteration_start" in event_types
    assert "phase" in event_types
    assert "thought" in event_types
    assert "resolved" in event_types
    assert "loop_end" in event_types

    assert "action" not in event_types
    assert "observation" not in event_types

    loop_end = _find_first(events, "loop_end")
    assert loop_end["data"]["decision"] == "resolved"
    assert loop_end["data"]["total_iterations"] == 1

    resolved = _find_first(events, "resolved")
    assert "A" in resolved["data"]["sections"]
    assert resolved["data"]["confidence"] == "high"
    assert len(resolved["data"]["steps"]) > 0

    assert ctx.resolved is True
    assert ctx.escalated is False
    assert ctx.iteration == 1
    assert ctx.final_report is not None


# ═══════════════════════════════════════════════════════════════════════════════
# 场景 B: 工具调用后 RESOLVED
# ═══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_two_rounds_tool_call_then_resolved():
    """第 1 轮 tool_call → 第 2 轮 DECISION: RESOLVED。"""
    provider = MockProvider(responses=[
        # Round 1: 调用 kubectl_execute
        _tool_call(
            tool_name="kubectl_execute",
            args={"command": "get pods -n default -o wide"},
            content="THOUGHT:\n首先查看 Pod 状态，了解重启情况。",
        ),
        # Round 2: RESOLVED
        _text("""THOUGHT:
第 1 轮确认 3 个 Pod 处于 CrashLoopBackOff。
分析完成，根因明确。

DECISION: RESOLVED
CONFIDENCE: medium

A. 事件摘要
3 个 Pod 因 ConfigMap 配置错误导致 CrashLoopBackOff。

B. 我需要的最少补充信息: 无。
C. 立即止血建议: 修复 ConfigMap。
D. 证据采集计划: 已完成。
E. 诊断决策树: CrashLoopBackOff → ConfigMap 错误。
F. 根因候选: ConfigMap 配置错误（确认）
G. 修复与改进: 修复配置。
H. 执行计划
[STEP 1] type=write tool=kubectl risk=low scope=default
  cmd: kubectl edit configmap myapp-config
  requires_approval: true
  rollback: kubectl apply -f backup-configmap.yaml"""),
    ])

    ctx = _make_ctx(provider=provider)
    events = await _collect_events(ctx)

    iterations = _find_events(events, "iteration_start")
    assert len(iterations) == 2

    # 第 1 轮应有 action + observation
    round1_actions = [e for e in events if e["type"] == "action" and e["data"].get("iteration") == 1]
    assert len(round1_actions) == 1
    assert round1_actions[0]["data"]["tool"] == "kubectl_execute"

    round1_obs = [e for e in events if e["type"] == "observation" and e["data"].get("iteration") == 1]
    assert len(round1_obs) == 1

    # 第 2 轮应是 resolved
    loop_end = _find_first(events, "loop_end")
    assert loop_end["data"]["decision"] == "resolved"
    assert loop_end["data"]["total_iterations"] == 2

    assert provider.call_count == 2
    assert ctx.resolved is True
    assert ctx.iteration == 2


# ═══════════════════════════════════════════════════════════════════════════════
# 场景 C: ESCALATE
# ═══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_escalate_immediately():
    """LLM 第一轮直接 ESCALATE → 验证 escalation 事件。"""
    provider = MockProvider(responses=[_text("""THOUGHT:
需要执行写操作但当前工具均为只读。

DECISION: ESCALATE
REASON: 需要执行 rollout restart，但仅支持只读工具
ACTION_NEEDED: kubectl rollout restart deploy/myapp -n production
RISK: medium""")])

    ctx = _make_ctx(provider=provider)
    events = await _collect_events(ctx)

    escalation = _find_first(events, "escalation")
    assert escalation is not None
    assert "rollout restart" in escalation["data"]["reason"]
    assert escalation["data"]["risk"] == "medium"

    loop_end = _find_first(events, "loop_end")
    assert loop_end["data"]["decision"] == "escalated"
    assert loop_end["data"]["total_iterations"] == 1

    assert ctx.escalated is True
    assert ctx.resolved is False


@pytest.mark.asyncio
async def test_escalate_high_risk():
    """ESCALATE with risk=high。"""
    provider = MockProvider(responses=[_text("""DECISION: ESCALATE
REASON: 需要删除损坏的 PVC，高风险操作
ACTION_NEEDED: kubectl delete pvc data-myapp-0
RISK: high""")])

    ctx = _make_ctx(provider=provider)
    events = await _collect_events(ctx)

    escalation = _find_first(events, "escalation")
    assert escalation["data"]["risk"] == "high"
    assert "delete pvc" in escalation["data"]["action_needed"]


# ═══════════════════════════════════════════════════════════════════════════════
# 场景 D: 多轮只读工具调用 → RESOLVED
# ═══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_multiple_read_rounds_then_resolved():
    """多轮 tool_calls → 最终 RESOLVED。"""
    provider = MockProvider(responses=[
        _tool_call("kubectl_execute", {"command": "get pods -n default"},
                   content="THOUGHT: 调查 Pod 状态"),
        _tool_call("kubectl_execute", {"command": "describe pod myapp-123 -n default"},
                   content="THOUGHT: 需要更详细的 Pod 信息"),
        _text("""THOUGHT: 证据充分
DECISION: RESOLVED
CONFIDENCE: high

A. 事件摘要: 问题已定位。B-H: 省略"""),
    ])

    ctx = _make_ctx(provider=provider)
    events = await _collect_events(ctx)

    actions = _find_events(events, "action")
    assert len(actions) == 2

    blocked = _find_events(events, "action_blocked")
    assert len(blocked) == 0

    assert ctx.resolved is True
    assert provider.call_count == 3
    assert ctx.iteration == 3


# ═══════════════════════════════════════════════════════════════════════════════
# 场景 E: 达到 max_iterations
# ═══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_max_iterations_limit():
    """LLM 永远返回 tool_call → max_iterations 触发强制 ESCALATE。"""
    provider = MockProvider(responses=[
        _tool_call("kubectl_execute", {"command": f"get pods -n default"},
                   content=f"THOUGHT: 第 {i} 轮调查")
        for i in range(1, 11)
    ])

    ctx = _make_ctx(provider=provider, max_iterations=5)
    events = await _collect_events(ctx)

    iterations = _find_events(events, "iteration_start")
    assert len(iterations) == 5

    escalation = _find_first(events, "escalation")
    assert escalation is not None
    assert "最大迭代次数" in escalation["data"]["reason"]

    loop_end = _find_first(events, "loop_end")
    assert loop_end["data"]["decision"] == "max_iterations"

    assert ctx.resolved is False
    assert ctx.escalated is False
    assert ctx.iteration == 5


@pytest.mark.asyncio
async def test_max_iterations_default_10():
    """默认 max_iterations=10，验证边界行为。"""
    provider = MockProvider(responses=[
        _tool_call("kubectl_execute", {"command": "get pods"},
                   content="THOUGHT: 调查")
        for _ in range(12)
    ])

    ctx = _make_ctx(provider=provider)
    events = await _collect_events(ctx)

    iterations = _find_events(events, "iteration_start")
    assert len(iterations) == 10

    loop_end = _find_first(events, "loop_end")
    assert loop_end["data"]["decision"] == "max_iterations"


# ═══════════════════════════════════════════════════════════════════════════════
# 场景 F: LLM 调用失败
# ═══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_llm_failure_first_call():
    """LLM 第一次调用就抛异常（iteration < 2）→ loop_end error。"""
    provider = MockProvider(raise_on=1)

    ctx = _make_ctx(provider=provider)
    events = await _collect_events(ctx)

    error_events = _find_events(events, "error")
    assert len(error_events) >= 1
    assert "LLM 调用失败" in error_events[0]["data"]["message"]

    loop_end = _find_first(events, "loop_end")
    assert loop_end is not None
    assert loop_end["data"]["decision"] == "error"


@pytest.mark.asyncio
async def test_llm_failure_after_first_success():
    """LLM 第 1 轮成功，第 2 轮抛异常 → iteration >= 2 时 ESCALATE。"""
    provider = MockProvider(
        responses=[
            _tool_call("kubectl_execute", {"command": "get pods"},
                       content="THOUGHT: 第一轮正常"),
        ],
        raise_on=2,
    )

    ctx = _make_ctx(provider=provider)
    events = await _collect_events(ctx)

    round1_actions = [e for e in events if e["type"] == "action" and e["data"].get("iteration") == 1]
    assert len(round1_actions) == 1

    error_events = _find_events(events, "error")
    assert len(error_events) >= 1

    escalation = _find_first(events, "escalation")
    assert escalation is not None
    assert "LLM 调用失败" in escalation["data"]["reason"]

    assert ctx.escalated is True


# ═══════════════════════════════════════════════════════════════════════════════
# 场景 G: LLM 返回无效输出
# ═══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_invalid_output_no_toolcall_no_decision():
    """LLM 返回纯文本但无 DECISION → error → skip 本轮。"""
    provider = MockProvider(responses=[
        _text("这个响应既没有函数调用，也没有DECISION标记"),
        _tool_call("kubectl_execute", {"command": "get pods"},
                   content="THOUGHT: 恢复正常"),
        _text("""THOUGHT: 诊断完成
DECISION: RESOLVED
CONFIDENCE: low

A. 事件摘要: 问题已分析。"""),
    ])

    ctx = _make_ctx(provider=provider)
    events = await _collect_events(ctx)

    error_events = _find_events(events, "error")
    assert len(error_events) >= 1
    assert "未输出有效的函数调用或 DECISION" in error_events[0]["data"]["message"]

    round2_actions = [e for e in events if e["type"] == "action" and e["data"].get("iteration") == 2]
    assert len(round2_actions) == 1

    assert ctx.resolved is True
    assert ctx.iteration == 3


@pytest.mark.asyncio
async def test_invalid_output_then_escalate():
    """LLM 连续无效输出直到 max_iterations → 触发上限 escalation。"""
    provider = MockProvider(responses=[
        _text(f"garbage output {i}") for i in range(10)
    ])

    ctx = _make_ctx(provider=provider, max_iterations=5)
    events = await _collect_events(ctx)

    error_events = _find_events(events, "error")
    assert len(error_events) == 5

    actions = _find_events(events, "action")
    assert len(actions) == 0

    loop_end = _find_first(events, "loop_end")
    assert loop_end["data"]["decision"] == "max_iterations"


# ═══════════════════════════════════════════════════════════════════════════════
# 消息历史累积验证
# ═══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_message_history_accumulation():
    """验证每轮后 messages 正确累积（function calling 格式）。"""
    provider = MockProvider(responses=[
        _tool_call("kubectl_execute", {"command": "get pods"},
                   content="THOUGHT: Round 1 thought"),
        _tool_call("prometheus_query", {"query": "up"},
                   content="THOUGHT: Round 2 thought"),
        _text("""THOUGHT: Round 3 thought - done
DECISION: RESOLVED
CONFIDENCE: medium

A. 事件摘要: 完成。"""),
    ])

    ctx = _make_ctx(provider=provider)
    await _collect_events(ctx)

    # 初始: system + user = 2
    # Round 1: assistant (tool_calls) + tool = 2
    # Round 2: assistant (tool_calls) + tool = 2
    # Round 3: RESOLVED (不追加消息)
    # Total: 2 + 4 = 6
    assert len(ctx.messages) >= 6

    assert ctx.messages[0]["role"] == "system"
    assert ctx.messages[1]["role"] == "user"
    assert "Pod crashloopbackoff" in ctx.messages[1]["content"]


# ═══════════════════════════════════════════════════════════════════════════════
# Trace 验证
# ═══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_trace_accumulation():
    """每一轮迭代都应追加一条 trace 记录。"""
    provider = MockProvider(responses=[
        _tool_call("kubectl_execute", {"command": "get pods"},
                   content="THOUGHT: Round 1"),
        _tool_call("prometheus_query", {"query": "up"},
                   content="THOUGHT: Round 2"),
        _text("""THOUGHT: Done
DECISION: ESCALATE
REASON: 无法自动修复
RISK: medium"""),
    ])

    ctx = _make_ctx(provider=provider)
    await _collect_events(ctx)

    assert len(ctx.trace) == 3
    assert ctx.trace[0]["iteration"] == 1
    assert ctx.trace[0]["decision"] == "continue"
    assert ctx.trace[1]["iteration"] == 2
    assert ctx.trace[2]["iteration"] == 3
    assert ctx.trace[2]["decision"] == "escalate"


# ═══════════════════════════════════════════════════════════════════════════════
# auto_approve_read 模式验证
# ═══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_auto_approve_read_true():
    """auto_approve_read=True 时 tool_call 自动执行。"""
    provider = MockProvider(responses=[
        _tool_call("kubectl_execute", {"command": "get pods"},
                   content="THOUGHT: 只读调查"),
        _text("""THOUGHT: 完成
DECISION: RESOLVED
CONFIDENCE: high

A. 事件摘要: done"""),
    ])

    ctx = _make_ctx(provider=provider, auto_approve_read=True)
    events = await _collect_events(ctx)

    actions = _find_events(events, "action")
    assert len(actions) == 1
    observations = _find_events(events, "observation")
    assert len(observations) == 1

    blocked = _find_events(events, "action_blocked")
    assert len(blocked) == 0


# ═══════════════════════════════════════════════════════════════════════════════
# loop_start 事件验证
# ═══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_loop_start_event():
    """第一个事件应为 loop_start，包含 session_id 和 tools 列表。"""
    provider = MockProvider(responses=[_text("""DECISION: RESOLVED
CONFIDENCE: low

A. 事件摘要: 快速分析。""")])

    ctx = _make_ctx(provider=provider, max_iterations=7)
    events = await _collect_events(ctx)

    loop_start = _find_first(events, "loop_start")
    assert loop_start is not None
    assert loop_start["data"]["session_id"] == "test-session-001"
    assert loop_start["data"]["max_iterations"] == 7
    assert loop_start["data"]["auto_approve_read"] is True
    assert "tools" in loop_start["data"]
    assert "kubectl_execute" in loop_start["data"]["tools"]


# ═══════════════════════════════════════════════════════════════════════════════
# Provider 接收 tools 参数验证
# ═══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_provider_receives_tools():
    """Provider.generate_react() 应收到 tools 参数。"""
    provider = MockProvider(responses=[_text("""DECISION: RESOLVED
CONFIDENCE: low

A. 事件摘要: done""")])

    ctx = _make_ctx(provider=provider)
    await _collect_events(ctx)

    # 验证第一次调用时 tools 参数已传递
    assert provider.call_count == 1
    call_tools = provider.calls[0].get("tools")
    assert call_tools is not None
    assert len(call_tools) == 3
    tool_names = [t["function"]["name"] for t in call_tools]
    assert "kubectl_execute" in tool_names
    assert "prometheus_query" in tool_names
    assert "loki_query" in tool_names


# ═══════════════════════════════════════════════════════════════════════════════
# 策略阻断测试
# ═══════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_read_tool_auto_approved_by_policy():
    """只读工具总是通过策略校验 → action 正常执行。"""
    policy = Policy(allowed_actions=["read"])  # 标准策略

    provider = MockProvider(responses=[
        _tool_call("kubectl_execute", {"command": "get pods"},
                   content="THOUGHT: 只读调查"),
        _text("""THOUGHT: 调查完成
DECISION: RESOLVED
CONFIDENCE: high

A. 事件摘要: 调查完成，系统正常。"""),
    ])

    ctx = _make_ctx(provider=provider, policy=policy)
    events = await _collect_events(ctx)

    # 只读操作应正常执行
    actions = _find_events(events, "action")
    assert len(actions) == 1
    assert actions[0]["data"]["tool"] == "kubectl_execute"

    # 不应被阻断
    blocked = _find_events(events, "action_blocked")
    assert len(blocked) == 0

    # 最终 RESOLVED
    assert ctx.resolved is True


@pytest.mark.asyncio
async def test_tool_with_prometheus_query():
    """prometheus_query 工具调用正常执行。"""
    provider = MockProvider(responses=[
        _tool_call("prometheus_query",
                   {"query": "sum(rate(container_cpu_usage_seconds_total[5m])) by (pod)"},
                   content="THOUGHT: 检查 CPU 使用率"),
        _text("""THOUGHT: CPU 指标正常
DECISION: RESOLVED
CONFIDENCE: medium

A. 事件摘要: CPU 使用正常。"""),
    ])

    ctx = _make_ctx(provider=provider)
    events = await _collect_events(ctx)

    actions = _find_events(events, "action")
    assert len(actions) == 1
    assert actions[0]["data"]["tool"] == "prometheus_query"
    assert "query" in actions[0]["data"]["args"]


@pytest.mark.asyncio
async def test_tool_with_loki_query():
    """loki_query 工具调用正常执行。"""
    provider = MockProvider(responses=[
        _tool_call("loki_query",
                   {"query": '{namespace="default"} |= "ERROR"'},
                   content="THOUGHT: 搜索错误日志"),
        _text("""THOUGHT: 日志正常
DECISION: RESOLVED
CONFIDENCE: medium

A. 事件摘要: 无异常日志。"""),
    ])

    ctx = _make_ctx(provider=provider)
    events = await _collect_events(ctx)

    actions = _find_events(events, "action")
    assert len(actions) == 1
    assert actions[0]["data"]["tool"] == "loki_query"
