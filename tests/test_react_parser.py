"""
test_react_parser.py — 验证 LLM 输出解析器对 Thought/Decision 文本的解析能力。

v0.4.0: ACTION 解析已移除（改为 function calling）。
        测试聚焦 THOUGHT 和 DECISION (RESOLVED / ESCALATE) 解析。

覆盖:
  - 终端状态 RESOLVED 解析 (含 A-H 报告)
  - 终端状态 ESCALATE 解析
  - 边界情况: 空输入、乱码、大小写混合
  - DECISION 优先级
"""

import pytest
from app.core.react_parser import (
    parse_react_output,
    ReactOutput,
    ReactThought,
    ReactAction,
    ReactDecision,
)


# ═══════════════════════════════════════════════════════════════════════════════
# THOUGHT only (no function calls, no decision)
# ═══════════════════════════════════════════════════════════════════════════════


def test_only_thought():
    """只有 THOUGHT 没有 DECISION——不应崩溃。"""
    text = """THOUGHT:
当前信息不足，需要收集更多数据。
计划先查看 Pod 状态。"""

    result = parse_react_output(text)

    assert not result.is_terminal
    assert result.action is None
    assert result.decision is None
    assert "当前信息不足" in result.thought.reasoning


def test_thought_multiline():
    """多行 THOUGHT 推理内容应完整保留。"""
    text = """THOUGHT:
第一行：确认问题范围。
第二行：缩小排查方向。
第三行：制定下一步计划。"""

    result = parse_react_output(text)

    assert "第一行" in result.thought.reasoning
    assert "第二行" in result.thought.reasoning
    assert "第三行" in result.thought.reasoning


def test_thought_with_special_characters():
    """THOUGHT 包含特殊字符。"""
    text = """THOUGHT:
错误率 5xx > 10%
延迟 P95 > 500ms
Pod: myapp-v2-7f8c9b6d4-x2k9j"""

    result = parse_react_output(text)

    assert "5xx > 10%" in result.thought.reasoning
    assert "P95 > 500ms" in result.thought.reasoning


# ═══════════════════════════════════════════════════════════════════════════════
# 终端状态 — RESOLVED
# ═══════════════════════════════════════════════════════════════════════════════


def test_parse_resolved_with_full_report():
    """解析完整的 RESOLVED 响应（含 A-H 报告）。"""
    text = """THOUGHT:
通过 kubectl_execute describe 确认 Pod 因内存限制过低导致 OOMKilled。
通过 prometheus_query 确认内存使用率达到 98%。
根因明确：memory limit 设置为 128Mi，实际使用峰值达 200Mi。

DECISION: RESOLVED
CONFIDENCE: high

A. 事件摘要
myapp Pod 反复 OOMKilled，因 memory limit (128Mi) 低于实际使用 (200Mi)。

B. 我需要的最少补充信息
无——已有充分证据。

C. 立即止血建议
提高 memory limit 到 256Mi 并重启。

D. 证据采集计划
已完成：kubectl describe、PromQL 内存查询、日志分析。

E. 诊断决策树
已定位 → 内存不足。

F. 根因候选
1. memory limit 过低（确认）

G. 修复与改进
调整 memory limit，添加内存告警。

H. 执行计划
[STEP 1] type=write tool=kubectl risk=low scope=default
  cmd: kubectl set resources deploy/myapp --limits=memory=256Mi
  rollback: kubectl set resources deploy/myapp --limits=memory=128Mi"""

    result = parse_react_output(text)

    assert result.is_terminal
    assert result.is_resolved
    assert not result.is_escalated
    assert result.decision is not None
    assert result.decision.type == "resolved"
    assert result.decision.confidence == "high"
    assert "A. 事件摘要" in result.decision.final_report
    assert "memory limit" in result.decision.final_report


def test_parse_resolved_medium_confidence():
    """CONFIDENCE=medium 的 RESOLVED。"""
    text = """DECISION: RESOLVED
CONFIDENCE: medium

A. 事件摘要
延迟升高可能与内存使用有关。"""

    result = parse_react_output(text)

    assert result.is_resolved
    assert result.decision.confidence == "medium"


def test_parse_resolved_low_confidence():
    """CONFIDENCE=low 的 RESOLVED。"""
    text = """DECISION: RESOLVED
CONFIDENCE: low

A. 事件摘要
当前信息不足以得出高置信度结论。"""

    result = parse_react_output(text)

    assert result.is_resolved
    assert result.decision.confidence == "low"


def test_parse_resolved_with_A_parenthesis_format():
    """A) 括号格式的 A-H 报告。"""
    text = """DECISION: RESOLVED
CONFIDENCE: high

A) 事件摘要
这是用 A) 格式的标题。

B) 补充信息
需要更多数据。"""

    result = parse_react_output(text)

    assert result.is_resolved
    assert "A) 事件摘要" in result.decision.final_report


def test_parse_resolved_without_confidence():
    """RESOLVED 但缺少 CONFIDENCE 字段——confidence 应为空字符串。"""
    text = """DECISION: RESOLVED

A. 事件摘要
没有置信度字段。"""

    result = parse_react_output(text)

    assert result.is_resolved
    assert result.decision.confidence == ""


def test_parse_resolved_no_A_report():
    """RESOLVED 但没有 A. 开头的报告——整个 DECISION body 就是 final_report。"""
    text = """DECISION: RESOLVED
CONFIDENCE: high
问题已解决，不需要详细报告。"""

    result = parse_react_output(text)

    assert result.is_resolved
    assert "问题已解决" in result.decision.final_report


# ═══════════════════════════════════════════════════════════════════════════════
# 终端状态 — ESCALATE
# ═══════════════════════════════════════════════════════════════════════════════


def test_parse_escalate_with_full_fields():
    """解析完整的 ESCALATE 响应。"""
    text = """THOUGHT:
需要执行 rollout restart 但所有工具均为只读。
这是唯一能止血的方案。

DECISION: ESCALATE
REASON: 需要执行 rollout restart 来恢复服务，但当前仅支持只读工具
ACTION_NEEDED: kubectl rollout restart deploy/myapp -n production
RISK: medium"""

    result = parse_react_output(text)

    assert result.is_terminal
    assert not result.is_resolved
    assert result.is_escalated
    assert result.decision is not None
    assert result.decision.type == "escalate"
    assert "rollout restart" in result.decision.reason
    assert "kubectl rollout restart" in result.decision.action_needed
    assert result.decision.risk == "medium"


def test_parse_escalate_minimal():
    """最小化的 ESCALATE（仅 REASON）。"""
    text = """DECISION: ESCALATE
REASON: 无法自动完成诊断，需要人工介入
RISK: low"""

    result = parse_react_output(text)

    assert result.is_escalated
    assert result.decision.reason == "无法自动完成诊断，需要人工介入"
    assert result.decision.risk == "low"
    assert result.decision.action_needed == ""


def test_parse_escalate_high_risk():
    """高风险 ESCALATE。"""
    text = """DECISION: ESCALATE
REASON: 确认需要删除损坏的 PVC
ACTION_NEEDED: kubectl delete pvc data-myapp-0 -n production
RISK: high"""

    result = parse_react_output(text)

    assert result.is_escalated
    assert result.decision.risk == "high"
    assert "delete pvc" in result.decision.action_needed


# ═══════════════════════════════════════════════════════════════════════════════
# 大小写处理
# ═══════════════════════════════════════════════════════════════════════════════


def test_lowercase_decision():
    """DECISION 关键字小写——应正常解析。"""
    text = """decision: RESOLVED
confidence: high

A. 事件摘要: 测试。"""

    result = parse_react_output(text)

    assert result.is_resolved


def test_mixed_case_decision():
    """DECISION 关键字大小写混合。"""
    text = """Decision: ESCALATE
reason: 需要人工处理
risk: low"""

    result = parse_react_output(text)

    assert result.is_escalated


# ═══════════════════════════════════════════════════════════════════════════════
# 边界与异常输入
# ═══════════════════════════════════════════════════════════════════════════════


def test_empty_input():
    """空字符串——返回空 ReactOutput。"""
    result = parse_react_output("")

    assert not result.is_terminal
    assert result.action is None
    assert result.decision is None
    assert result.thought.reasoning == ""
    assert result.raw == ""


def test_garbage_input():
    """完全无关的文本——所有字段为空。"""
    result = parse_react_output("asdfghjkl 12345 乱码")

    assert not result.is_terminal
    assert result.action is None
    assert result.decision is None


def test_whitespace_only():
    """全是空白的输入。"""
    result = parse_react_output("   \n  \n  \t  ")

    assert not result.is_terminal
    assert result.action is None
    assert result.decision is None


def test_raw_preserved():
    """原始输出应完整保留在 raw 字段。"""
    text = """THOUGHT: test
DECISION: RESOLVED
CONFIDENCE: high

A. 事件摘要: done"""

    result = parse_react_output(text)
    assert result.raw == text


# ═══════════════════════════════════════════════════════════════════════════════
# DECISION 优先级
# ═══════════════════════════════════════════════════════════════════════════════


def test_multiple_decisions_first_wins():
    """多个 DECISION——正则只匹配第一个。"""
    text = """DECISION: RESOLVED
CONFIDENCE: high
A. 事件摘要: 第一个

DECISION: ESCALATE
REASON: 第二个被忽略"""

    result = parse_react_output(text)

    assert result.is_resolved  # 第一个生效
    assert "第一个" in result.decision.final_report


# ═══════════════════════════════════════════════════════════════════════════════
# ReactOutput / dataclass 默认值
# ═══════════════════════════════════════════════════════════════════════════════


def test_react_output_defaults():
    """ReactOutput 默认 konstruktor 值。"""
    output = ReactOutput()

    assert output.thought.reasoning == ""
    assert output.action is None
    assert output.decision is None
    assert output.raw == ""
    assert not output.is_terminal
    assert not output.is_resolved
    assert not output.is_escalated


def test_react_thought_default():
    """ReactThought 默认值。"""
    thought = ReactThought()
    assert thought.reasoning == ""


def test_react_action_default():
    """ReactAction 默认值（保留 dataclass 以兼容既有引用）。"""
    action = ReactAction()
    assert action.tool == ""
    assert action.type == "read"
    assert action.risk == "low"
    assert action.cmd == ""
    assert action.query == ""
    assert action.scope == ""
    assert action.reasoning == ""


def test_react_decision_default():
    """ReactDecision 默认值。"""
    decision = ReactDecision()
    assert decision.type == ""
    assert decision.reason == ""
    assert decision.confidence == ""
    assert decision.final_report == ""
    assert decision.action_needed == ""
    assert decision.risk == ""


# ═══════════════════════════════════════════════════════════════════════════════
# ReactAction.to_dict (保留兼容)
# ═══════════════════════════════════════════════════════════════════════════════


def test_action_to_dict():
    """to_dict() 应排除 reasoning 和内部字段。"""
    action = ReactAction(
        tool="kubectl",
        type="read",
        risk="low",
        cmd="kubectl get pods",
        query="",
        scope="default",
        reasoning="这是一个调查步骤",
    )

    d = action.to_dict()

    assert d == {
        "tool": "kubectl",
        "type": "read",
        "risk": "low",
        "cmd": "kubectl get pods",
        "query": "",
        "scope": "default",
    }
    assert "reasoning" not in d
