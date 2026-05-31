"""
test_sections.py — 验证 A-H 段解析、STEP 提取和占位符替换。

覆盖:
  - parse_sections: 完整 A-H 段解析 / 缺失段 / 空输入
  - parse_steps:   [STEP n] 块提取 / 各字段解析 / 多步骤 / 空输入
  - fill_placeholders: namespace / ingress_ns / 无匹配
"""

import pytest
from app.core.sections import parse_sections, parse_steps, fill_placeholders


# ═══════════════════════════════════════════════════════════════════════════════
# parse_sections
# ═══════════════════════════════════════════════════════════════════════════════


def test_parse_full_ah_report():
    """解析完整 A-H 八段报告。"""
    text = """A. 事件摘要
Pod myapp 因 OOMKilled 反复重启。

B. 我需要的最少补充信息
无——已有充分证据。

C. 立即止血建议
提高 memory limit 到 256Mi。

D. 证据采集计划
kubectl describe + PromQL 内存查询。

E. 诊断决策树
内存不足 → 提高 limit。

F. 根因候选
1. memory limit 过低（确认）

G. 修复与改进
调整 memory limit，增加内存告警。

H. 执行计划
[STEP 1] type=write tool=kubectl risk=low scope=default
  cmd: kubectl set resources deploy/myapp --limits=memory=256Mi"""

    sections = parse_sections(text)

    assert len(sections) == 8
    assert "Pod myapp 因 OOMKilled 反复重启" in sections["A"]
    assert "提高 memory limit" in sections["C"]
    assert "[STEP 1]" in sections["H"]
    assert "memory limit 过低" in sections["F"]


def test_parse_sections_partial():
    """只包含部分段的报告——缺失段应为空字符串。"""
    text = """A. 事件摘要
简短的摘要。

D. 证据采集计划
直接跳到 D 段。

H. 执行计划
只有 A、D、H 三段。"""

    sections = parse_sections(text)

    assert "简短的摘要" in sections["A"]
    assert sections["B"] == ""
    assert sections["C"] == ""
    assert "直接跳到 D 段" in sections["D"]
    assert sections["E"] == ""
    assert sections["F"] == ""
    assert sections["G"] == ""
    assert "只有 A、D、H 三段" in sections["H"]


def test_parse_sections_multiline_content():
    """每个段包含多行内容。"""
    text = """A. 事件摘要
第一行摘要信息。
第二行补充信息。
第三行更多细节。

B. 我需要的最少补充信息
- 项目一
- 项目二
- 项目三"""

    sections = parse_sections(text)

    assert "第一行摘要信息" in sections["A"]
    assert "第二行补充信息" in sections["A"]
    assert "第三行更多细节" in sections["A"]
    assert "项目一" in sections["B"]
    assert "项目二" in sections["B"]


def test_parse_sections_empty():
    """空输入——所有段为空。"""
    sections = parse_sections("")

    assert all(v == "" for v in sections.values())
    assert len(sections) == 8


def test_parse_sections_no_section_headers():
    """无 A-H 段标题的文本——全部归类到最后识别的段或忽略。"""
    text = "这是一段没有 A-H 段标题的普通文本。"

    sections = parse_sections(text)

    # 没有标题 —— 所有段应为空
    assert all(v == "" for v in sections.values())


def test_parse_sections_single_letter_labels():
    """确保只匹配 A-H 而非其他字母。"""
    text = """A. 事件摘要
这是 A 段。

X. 无效段
这不应被识别。

B. 补充信息
这是 B 段。"""

    sections = parse_sections(text)

    assert "这是 A 段" in sections["A"]
    assert "这是 B 段" in sections["B"]
    assert "X" not in sections
    # X 段内容可能被追加到前面的段或忽略


def test_parse_sections_duplicate_labels():
    """重复的段标题——后出现的覆盖前面的。"""
    text = """A. 事件摘要
第一次出现。

B. 补充信息
中间的 B 段。

A. 事件摘要
第二次出现（覆盖）。"""

    sections = parse_sections(text)

    # 第二个 A 覆盖第一个
    assert "第二次出现" in sections["A"]
    assert "第一次出现" not in sections["A"]


# ═══════════════════════════════════════════════════════════════════════════════
# parse_steps
# ═══════════════════════════════════════════════════════════════════════════════


def test_parse_single_step():
    """解析单条 [STEP n] 块。"""
    text = """[STEP 1] type=read tool=kubectl risk=low scope=default
  cmd: kubectl -n default get pods -o wide
  success_criteria: 所有 Pod Running
  requires_approval: true
  rollback: none（只读命令，无需回退）"""

    steps = parse_steps(text)

    assert len(steps) == 1
    step = steps[0]
    assert step["step_number"] == 1
    assert step["type"] == "read"
    assert step["tool"] == "kubectl"
    assert step["risk"] == "low"
    assert step["scope"] == "default"
    assert "kubectl -n default get pods" in step["cmd"]
    assert step["requires_approval"] is True
    assert step["rollback"] == "none（只读命令，无需回退）"


def test_parse_multiple_steps():
    """解析多条 [STEP n] 块。"""
    text = """[STEP 1] type=read tool=kubectl risk=low scope=default
  cmd: kubectl -n default get pods
  success_criteria: 所有 Pod Running
  requires_approval: true
  rollback: none

[STEP 2] type=read tool=promql risk=low scope=default
  query: sum(rate(nginx_ingress_controller_requests[5m])) by (namespace, ingress)
  success_criteria: 5xx 速率接近 0
  requires_approval: true
  rollback: none

[STEP 3] type=write tool=kubectl risk=medium scope=default
  cmd: kubectl set resources deploy/myapp --limits=memory=256Mi
  success_criteria: Pod 重启后 Running
  requires_approval: true
  rollback: kubectl set resources deploy/myapp --limits=memory=128Mi"""

    steps = parse_steps(text)

    assert len(steps) == 3

    assert steps[0]["step_number"] == 1
    assert steps[0]["tool"] == "kubectl"
    assert steps[0]["type"] == "read"

    assert steps[1]["step_number"] == 2
    assert steps[1]["tool"] == "promql"
    assert "nginx_ingress_controller_requests" in steps[1]["query"]

    assert steps[2]["step_number"] == 3
    assert steps[2]["type"] == "write"
    assert steps[2]["risk"] == "medium"


def test_parse_step_with_query():
    """STEP 含 query 字段（PromQL / LogQL）。"""
    text = """[STEP 1] type=read tool=promql risk=low scope=production
  query: histogram_quantile(0.95, sum(rate(http_request_duration_seconds_bucket[5m])) by (le))
  success_criteria: P95 < 500ms
  requires_approval: false
  rollback: none"""

    steps = parse_steps(text)

    assert len(steps) == 1
    assert steps[0]["tool"] == "promql"
    assert "histogram_quantile" in steps[0]["query"]
    assert steps[0]["requires_approval"] is False


def test_parse_step_requires_approval_false():
    """requires_approval: false 的 step。"""
    text = """[STEP 1] type=read tool=kubectl risk=low scope=default
  cmd: kubectl get pods
  success_criteria: ok
  requires_approval: false
  rollback: none"""

    steps = parse_steps(text)

    assert steps[0]["requires_approval"] is False


def test_parse_step_requires_approval_defaults_true():
    """无 requires_approval 字段——默认为 True。"""
    text = """[STEP 1] type=read tool=kubectl risk=low scope=default
  cmd: kubectl get pods
  success_criteria: ok
  rollback: none"""

    steps = parse_steps(text)

    assert steps[0]["requires_approval"] is True


def test_parse_step_missing_optional_fields():
    """缺失 cmd / query / success_criteria / rollback 等可选字段——应为空字符串。"""
    text = """[STEP 1] type=read tool=kubectl risk=low scope=default"""

    steps = parse_steps(text)

    assert len(steps) == 1
    assert steps[0]["cmd"] == ""
    assert steps[0]["query"] == ""
    assert steps[0]["success_criteria"] == ""
    assert steps[0]["rollback"] == "none"


def test_parse_steps_empty():
    """空的 H 段——返回空列表。"""
    steps = parse_steps("")
    assert steps == []


def test_parse_steps_no_step_blocks():
    """无 [STEP n] 块的文本——返回空列表。"""
    text = "这是 H 段的普通文本，没有 STEP 块。"
    steps = parse_steps(text)
    assert steps == []


def test_parse_steps_malformed_step_header():
    """STEP 头部格式错误（缺少字段）——跳过该 block。"""
    text = """[STEP 1] type=read
  cmd: kubectl get pods

[STEP 2] type=read tool=kubectl risk=low scope=default
  cmd: kubectl get svc"""

    steps = parse_steps(text)

    # 只有 STEP 2 格式正确
    assert len(steps) == 1
    assert steps[0]["step_number"] == 2


def test_parse_steps_with_newlines_in_cmd():
    """cmd 值跨多行——应正确提取。"""
    text = """[STEP 1] type=read tool=kubectl risk=low scope=default
  cmd: kubectl -n default get pods \\
    --sort-by=.metadata.creationTimestamp \\
    -o wide
  success_criteria: 状态正确
  requires_approval: true
  rollback: none"""

    steps = parse_steps(text)

    assert len(steps) == 1
    assert "--sort-by" in steps[0]["cmd"]


def test_parse_step_numbers_out_of_order():
    """STEP 编号不连续——保留原始编号。"""
    text = """[STEP 3] type=read tool=kubectl risk=low scope=default
  cmd: kubectl get pods
  success_criteria: ok
  requires_approval: true
  rollback: none

[STEP 7] type=read tool=promql risk=low scope=default
  query: up
  success_criteria: ok
  requires_approval: true
  rollback: none"""

    steps = parse_steps(text)

    assert len(steps) == 2
    assert steps[0]["step_number"] == 3
    assert steps[1]["step_number"] == 7


# ═══════════════════════════════════════════════════════════════════════════════
# fill_placeholders
# ═══════════════════════════════════════════════════════════════════════════════


def test_fill_namespace_placeholder():
    """替换 <your-namespace> 占位符。"""
    text = "kubectl -n <your-namespace> get pods"
    context = {"namespace": "production"}

    result = fill_placeholders(text, context)

    assert "kubectl -n production get pods" == result
    assert "<your-namespace>" not in result


def test_fill_ns_short_placeholder():
    """替换 <ns> 短占位符。"""
    text = "kubectl -n <ns> describe pod"
    context = {"namespace": "staging"}

    result = fill_placeholders(text, context)

    assert "kubectl -n staging describe pod" == result
    assert "<ns>" not in result


def test_fill_ingress_ns_placeholder():
    """替换 <your-ingress-ns> 占位符。"""
    text = "kubectl -n <your-ingress-ns> logs -l app=ingress"
    context = {"ingress_ns": "ingress-nginx"}

    result = fill_placeholders(text, context)

    assert "kubectl -n ingress-nginx logs" in result
    assert "<your-ingress-ns>" not in result


def test_fill_ingress_ns_short_placeholder():
    """替换 <ingress-ns> 短占位符。"""
    text = "kubectl -n <ingress-ns> get pods"
    context = {"ingress_ns": "nginx-ingress"}

    result = fill_placeholders(text, context)

    assert "kubectl -n nginx-ingress get pods" in result


def test_fill_all_placeholders():
    """同时替换所有占位符。"""
    text = "kubectl -n <your-namespace> get pods && kubectl -n <your-ingress-ns> logs ingress"
    context = {"namespace": "prod", "ingress_ns": "ingress-prod"}

    result = fill_placeholders(text, context)

    assert "kubectl -n prod get pods" in result
    assert "kubectl -n ingress-prod logs" in result
    assert "<your-namespace>" not in result
    assert "<your-ingress-ns>" not in result


def test_fill_placeholder_environment_fallback():
    """namespace 为空时 fallback 到 environment 字段。"""
    text = "kubectl -n <your-namespace> get pods"
    context = {"environment": "dev-env"}

    result = fill_placeholders(text, context)

    assert "kubectl -n dev-env get pods" == result


def test_fill_placeholder_namespace_priority():
    """namespace 存在时优先使用 namespace（而非 environment）。"""
    text = "kubectl -n <your-namespace> get pods"
    context = {"namespace": "production", "environment": "staging"}

    result = fill_placeholders(text, context)

    assert "production" in result
    assert "staging" not in result


def test_fill_placeholder_no_context():
    """context 为空——占位符保留原样。"""
    text = "kubectl -n <your-namespace> get pods"
    context = {}

    result = fill_placeholders(text, context)

    assert result == text  # 无替换


def test_fill_placeholder_empty_values():
    """namespace 和 ingress_ns 为空字符串——不替换。"""
    text = "kubectl -n <your-namespace> get pods"
    context = {"namespace": "", "ingress_ns": ""}

    result = fill_placeholders(text, context)

    assert result == text  # 空值不替换


def test_fill_placeholder_no_placeholders_in_text():
    """文本中无占位符——原样返回。"""
    text = "kubectl get pods -n default"
    context = {"namespace": "production"}

    result = fill_placeholders(text, context)

    assert result == text


def test_fill_multiple_occurrences():
    """同一占位符出现多次——全部替换。"""
    text = "<your-namespace> 的 Pod 在 <your-namespace> 的 ns 下"
    context = {"namespace": "prod"}

    result = fill_placeholders(text, context)

    assert result.count("prod") == 2
    assert "<your-namespace>" not in result
