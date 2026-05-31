"""
test_observation.py — 验证 build_observation 函数对各种执行结果的摘要能力。

覆盖三种工具类型:
  - kubectl: 表格输出 / describe 输出 / logs 输出 / 错误场景
  - promql: 正常结果 / 空结果 / summary 解析
  - logql:  正常结果 / 空结果 / 关键词提取

同时验证:
  - 执行失败的 edge case
  - 空输出的情况
  - 混合 stderr 的情况
"""

import pytest
from app.core.observation import build_observation


# ═══════════════════════════════════════════════════════════════════════════════
# kubectl — 表格输出 (kubectl get ...)
# ═══════════════════════════════════════════════════════════════════════════════


def test_kubectl_table_all_running():
    """kubectl get pods 表格式输出 — 全部 Running。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": (
            "NAME                     READY   STATUS    RESTARTS   AGE\n"
            "myapp-7f8c9b6d4-x2k9j   1/1     Running   0          5d\n"
            "myapp-7f8c9b6d4-y3m8n   1/1     Running   0          5d\n"
            "myapp-7f8c9b6d4-z4p5q   1/1     Running   0          5d\n"
        ),
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "总资源数: 3" in obs
    assert "Running: 3" in obs
    assert "Ready: 3" in obs
    assert "exit_code: 0" in obs


def test_kubectl_table_mixed_status():
    """混合状态：Running / CrashLoopBackOff / Pending。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": (
            "NAME                     READY   STATUS             RESTARTS   AGE\n"
            "myapp-v1-abcd1234        1/1     Running            0          2d\n"
            "myapp-v1-abcd5678        0/1     CrashLoopBackOff   15         2d\n"
            "myapp-v1-abcd9012        1/1     Running            0          2d\n"
            "myapp-v1-abcd3456        0/1     Pending            0          1h\n"
            "myapp-v1-abcd7890        0/1     ImagePullBackOff   3          30m\n"
        ),
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "总资源数: 5" in obs
    assert "Running: 2" in obs
    assert "CrashLoopBackOff: 1" in obs
    assert "Pending: 1" in obs
    assert "异常资源" in obs
    assert "ImagePullBackOff" in obs or "myapp-v1-abcd7890" in obs


def test_kubectl_table_only_crashloop():
    """全部 Pod 都是 CrashLoopBackOff。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": (
            "NAME                 READY   STATUS             RESTARTS   AGE\n"
            "myapp-1             0/1     CrashLoopBackOff   99         1h\n"
            "myapp-2             0/1     CrashLoopBackOff   87         1h\n"
        ),
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "总资源数: 2" in obs
    assert "CrashLoopBackOff: 2" in obs
    assert "Running" not in obs  # 没有 Running


def test_kubectl_table_empty():
    """kubectl get 输出只有表头，无数据行。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": "NAME   READY   STATUS   RESTARTS   AGE\n",
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "总资源数: 0" in obs


# ═══════════════════════════════════════════════════════════════════════════════
# kubectl — describe 输出
# ═══════════════════════════════════════════════════════════════════════════════


def test_kubectl_describe_with_events():
    """kubectl describe pod 输出含 Events。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": (
            "Name:             myapp-7f8c9b6d4-x2k9j\n"
            "Namespace:        production\n"
            "State:            Waiting (CrashLoopBackOff)\n"
            "Reason:           CrashLoopBackOff\n"
            "Conditions:\n"
            "  Initialized      True    ok\n"
            "  Ready            False   ContainersNotReady\n"
            "  ContainersReady  False   CrashLoopBackOff\n"
            "Events:\n"
            "  Type     Reason     Age   Message\n"
            "  Warning  BackOff    5m    Back-off restarting failed container\n"
            "  Warning  Unhealthy  3m    Liveness probe failed: timeout\n"
            "  Normal   Pulled     1h    Container image already present\n"
        ),
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "CrashLoopBackOff" in obs
    assert "最近事件" in obs
    assert "BackOff" in obs
    assert "Unhealthy" in obs
    assert "ContainersNotReady" in obs


def test_kubectl_describe_oomkilled():
    """kubectl describe 显示 OOMKilled。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": (
            "Name:    myapp-7f8c9b6d4-x2k9j\n"
            "State:   Terminated (OOMKilled)\n"
            "Reason:  OOMKilled\n"
            "Exit Code: 137\n"
            "Conditions:\n"
            "  Ready  False  PodFailed\n"
            "Events:\n"
            "  Warning  OOMKilling  2m  Memory usage exceeded limit\n"
        ),
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "OOMKilled" in obs
    assert "OOMKilling" in obs


def test_kubectl_describe_no_events():
    """describe 输出无 Events 段。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": (
            "Name:    myapp-7f8c9b6d4-x2k9j\n"
            "State:   Running\n"
            "Conditions:\n"
            "  Ready  True  ok\n"
        ),
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "Running" in obs
    assert "最近事件" not in obs  # 无 Events
    assert "Condition Ready: True (ok)" in obs


# ═══════════════════════════════════════════════════════════════════════════════
# kubectl — logs 输出
# ═══════════════════════════════════════════════════════════════════════════════


def test_kubectl_logs_with_errors():
    """kubectl logs 输出含 panic / error / fatal。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": (
            "2024-01-15T10:00:00Z INFO  Starting application\n"
            "2024-01-15T10:00:01Z ERROR Database connection failed\n"
            "2024-01-15T10:00:02Z panic: runtime error: invalid memory address\n"
            "2024-01-15T10:00:03Z FATAL: cannot recover\n"
            "2024-01-15T10:00:04Z Exception in thread main\n"
            "2024-01-15T10:00:05Z Traceback (most recent call last):\n"
        ),
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "发现" in obs
    assert "错误/异常日志行" in obs
    assert "Database connection failed" in obs or "ERROR" in obs


def test_kubectl_logs_clean():
    """正常日志——无错误关键词。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": (
            "2024-01-15T10:00:00Z INFO  Request processed: GET /health\n"
            "2024-01-15T10:00:01Z INFO  Request processed: GET /api\n"
            "2024-01-15T10:00:02Z INFO  Request processed: POST /data\n"
        ),
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    # 无错误关键词时应 fallback 到输出预览
    assert "输出预览" in obs or "Request processed" in obs


# ═══════════════════════════════════════════════════════════════════════════════
# kubectl — 错误 / 失败场景
# ═══════════════════════════════════════════════════════════════════════════════


def test_kubectl_command_failed():
    """kubectl 命令执行失败——带 error 信息。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": 1,
        "stdout": "",
        "stderr": "Error from server (NotFound): pods \"nonexistent\" not found",
        "error": "kubectl returned non-zero exit code",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "执行失败" in obs
    assert "NotFound" in obs or "nonexistent" in obs


def test_kubectl_timeout():
    """kubectl 超时。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": -1,
        "stdout": "",
        "stderr": "timeout after 30s",
        "error": "timeout after 30s",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "执行失败" in obs
    assert "timeout" in obs


def test_kubectl_success_no_output():
    """exit_code=0 但没有 stdout——如 kubectl apply (dry-run)。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": "",
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "无输出" in obs or "exit_code" in obs


# ═══════════════════════════════════════════════════════════════════════════════
# PromQL
# ═══════════════════════════════════════════════════════════════════════════════


def test_promql_vector_result():
    """PromQL instant query 返回 vector 结果。"""
    action = {"tool": "promql", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": '{"status":"success","data":{"resultType":"vector","result":[]}}',
        "stderr": "",
        "error": "",
        "summary": {
            "resultType": "vector",
            "series_count": 3,
            "top_values": [
                {
                    "metric": {"namespace": "prod", "pod": "myapp-1"},
                    "value": [1705310000, "250000000"],
                },
                {
                    "metric": {"namespace": "prod", "pod": "myapp-2"},
                    "value": [1705310000, "310000000"],
                },
            ],
        },
    }

    obs = build_observation(action, result)

    assert "结果类型: vector" in obs
    assert "时间序列数: 3" in obs
    assert "myapp-1" in obs
    assert "myapp-2" in obs
    assert "namespace=prod" in obs


def test_promql_empty_result():
    """PromQL 查询无匹配——指标不存在或 label 不匹配。"""
    action = {"tool": "promql", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": '{"status":"success","data":{"resultType":"vector","result":[]}}',
        "stderr": "",
        "error": "",
        "summary": {
            "resultType": "vector",
            "series_count": 0,
            "top_values": [],
        },
    }

    obs = build_observation(action, result)

    assert "时间序列数: 0" in obs
    assert "无结果" in obs or "不存在" in obs


def test_promql_no_summary():
    """PromQL 无 summary——直接展示 stdout 预览。"""
    action = {"tool": "promql", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": '{"status":"success","data":{"resultType":"vector","result":[{"metric":{"__name__":"up"},"value":[1705310000,"1"]}]}}',
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    # 无 summary 时用 stdout 预览
    assert "PromQL 响应" in obs


# ═══════════════════════════════════════════════════════════════════════════════
# LogQL
# ═══════════════════════════════════════════════════════════════════════════════


def test_logql_with_entries():
    """LogQL 返回日志条目——含关键词摘要。"""
    action = {"tool": "logql", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": "[log line 1]\n[log line 2]\n",
        "stderr": "",
        "error": "",
        "summary": {
            "streams": 2,
            "total_entries": 150,
            "top_error_keywords": [
                {"keyword": "timeout", "count": 45},
                {"keyword": "error", "count": 30},
                {"keyword": "connect", "count": 15},
            ],
        },
    }

    obs = build_observation(action, result)

    assert "日志流数: 2" in obs
    assert "总日志条数: 150" in obs
    assert "高频关键词" in obs
    assert "timeout(45)" in obs
    assert "error(30)" in obs


def test_logql_empty_result():
    """LogQL 无匹配日志。"""
    action = {"tool": "logql", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": "",
        "stderr": "",
        "error": "",
        "summary": {
            "streams": 0,
            "total_entries": 0,
            "top_error_keywords": [],
        },
    }

    obs = build_observation(action, result)

    assert "日志流数: 0" in obs
    assert "总日志条数: 0" in obs
    assert "无匹配日志" in obs or "该关键字无记录" in obs


def test_logql_no_summary():
    """LogQL 无 summary——直接展示 stdout。"""
    action = {"tool": "logql", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": "some raw log line",
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "LogQL 响应" in obs
    assert "some raw log line" in obs


# ═══════════════════════════════════════════════════════════════════════════════
# 未知 tool
# ═══════════════════════════════════════════════════════════════════════════════


def test_unknown_tool():
    """未知工具类型——应 fallback 到通用输出。"""
    action = {"tool": "unknown_tool", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": "some output",
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "exit_code: 0" in obs
    assert "some output" not in obs  # 未知 tool 不输出 stdout


# ═══════════════════════════════════════════════════════════════════════════════
# 边界情况
# ═══════════════════════════════════════════════════════════════════════════════


def test_empty_stdout_and_summary():
    """完全空的正常输出。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": 0,
        "stdout": "",
        "stderr": "",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "无输出" in obs


def test_stderr_with_nonzero_exit():
    """exit_code != 0 且有 stderr——应包含 stderr。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    result = {
        "exit_code": 1,
        "stdout": "",
        "stderr": "Error: connection refused",
        "error": "",
        "summary": {},
    }

    obs = build_observation(action, result)

    assert "exit_code: 1" in obs
    assert "connection refused" in obs


def test_very_long_stdout():
    """超长 stdout——observation 不应崩溃。"""
    action = {"tool": "kubectl", "type": "read", "risk": "low"}
    long_line = "data " * 5000  # 25KB of data
    result = {
        "exit_code": 0,
        "stdout": long_line,
        "stderr": "",
        "error": "",
        "summary": {},
    }

    # 应正常返回，不抛异常
    obs = build_observation(action, result)
    assert isinstance(obs, str)
    assert len(obs) > 0
