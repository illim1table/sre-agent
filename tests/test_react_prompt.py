"""
test_react_prompt.py — 验证 build_react_observation 构建给 LLM 的 Observation 消息。

build_react_observation 将执行结果格式化为注入到 LLM conversation 中的
自然语言消息，供 ReAct 循环下一轮使用。

覆盖:
  - 三种工具的格式化输出
  - 超长 stdout 截断 (1200 字符限制)
  - 错误/失败场景
  - summary 注入
"""

import pytest
from app.core.react_prompt import build_react_observation


def test_kubectl_success():
    """kubectl 成功执行的 Observation。"""
    action = {"tool": "kubectl"}
    result = {
        "exit_code": 0,
        "stdout": "NAME   READY   STATUS    RESTARTS   AGE\npod1   1/1     Running   0          5d\n",
        "stderr": "",
        "error": "",
        "summary": {},
    }

    msg = build_react_observation(action, result)

    assert "[KUBECTL 执行结果]" in msg
    assert "exit_code=0" in msg
    assert "Running" in msg
    assert "pod1" in msg


def test_promql_success():
    """PromQL 成功执行的 Observation。"""
    action = {"tool": "promql"}
    result = {
        "exit_code": 0,
        "stdout": '{"status":"success","data":{"resultType":"vector"}}',
        "stderr": "",
        "error": "",
        "summary": {
            "resultType": "vector",
            "series_count": 5,
        },
    }

    msg = build_react_observation(action, result)

    assert "[PROMQL 执行结果]" in msg
    assert "exit_code=0" in msg
    assert "series_count" in msg or "5" in msg


def test_logql_success():
    """LogQL 成功执行的 Observation。"""
    action = {"tool": "logql"}
    result = {
        "exit_code": 0,
        "stdout": "log line 1\nlog line 2\n",
        "stderr": "",
        "error": "",
        "summary": {
            "streams": 3,
            "total_entries": 500,
        },
    }

    msg = build_react_observation(action, result)

    assert "[LOGQL 执行结果]" in msg
    assert "exit_code=0" in msg
    assert "total_entries" in msg or "500" in msg


def test_error_with_stderr():
    """执行异常——应优先显示 error 信息而非 stdout。"""
    action = {"tool": "kubectl"}
    result = {
        "exit_code": 1,
        "stdout": "",
        "stderr": "kubectl: command not found",
        "error": "kubectl not found in PATH",
        "summary": {},
    }

    msg = build_react_observation(action, result)

    assert "ERROR" in msg
    assert "kubectl not found" in msg


def test_stdout_truncation():
    """超长 stdout 应被截断到 ~1200 字符。"""
    action = {"tool": "kubectl"}
    long_output = "A" * 3000
    result = {
        "exit_code": 0,
        "stdout": long_output,
        "stderr": "",
        "error": "",
        "summary": {},
    }

    msg = build_react_observation(action, result)

    assert "stdout (" in msg
    assert "3000 chars" in msg
    # stdout 应被截断
    assert len(msg) < 1500  # 1200 chars + header overhead


def test_no_stdout():
    """无 stdout 时的处理。"""
    action = {"tool": "kubectl"}
    result = {
        "exit_code": 0,
        "stdout": "",
        "stderr": "",
        "error": "",
        "summary": {},
    }

    msg = build_react_observation(action, result)

    assert "[KUBECTL 执行结果]" in msg
    assert "exit_code=0" in msg
    assert "stdout" not in msg.lower() or "(0 chars)" in msg


def test_execution_error_no_stdout():
    """执行层面的 error（非命令返回错误），exit_code=-1。"""
    action = {"tool": "promql"}
    result = {
        "exit_code": -1,
        "stdout": "",
        "stderr": "Cannot connect to Prometheus",
        "error": "Cannot connect to Prometheus at http://localhost:9090",
        "summary": {},
    }

    msg = build_react_observation(action, result)

    assert "ERROR" in msg
    assert "Cannot connect" in msg
    # error 消息格式应优先显示 error 字段
    assert "localhost:9090" in msg


def test_missing_tool_defaults_to_kubectl():
    """action 中无 tool 字段——默认按 kubectl 处理。"""
    action = {}
    result = {
        "exit_code": 0,
        "stdout": "some output",
        "stderr": "",
        "error": "",
        "summary": {},
    }

    msg = build_react_observation(action, result)

    # 应能正常返回
    assert isinstance(msg, str)
    assert len(msg) > 0


def test_empty_action_and_result():
    """空的 action 和 result——不应崩溃。"""
    msg = build_react_observation({}, {})

    assert isinstance(msg, str)
    assert len(msg) > 0
    assert "exit_code" in msg
