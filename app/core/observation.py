"""
Observation 模块 —— 将执行结果总结为 LLM 可理解的 Observation 文本。

从 executor 返回的原始结果（exit_code / stdout / stderr / summary）中
提取关键信号，生成结构化的自然语言摘要，供 ReAct loop 下一轮使用。
"""

from __future__ import annotations

import re


def build_observation(
    action: dict,
    exec_result: dict,
) -> str:
    """将执行结果构建为 Observation 文本用于 LLM 下一轮输入。

    action: {tool, type, risk, cmd, query, scope}
    exec_result: {exit_code, stdout, stderr, error, summary}
    """
    tool = action.get("tool", "kubectl")
    exit_code = exec_result.get("exit_code", -1)
    stdout = exec_result.get("stdout", "")
    stderr = exec_result.get("stderr", "")
    error = exec_result.get("error", "")
    summary = exec_result.get("summary", {})

    lines = [f"[Observation — {tool} 执行结果]"]

    if error and exit_code != 0:
        lines.append(f"执行失败: {error}")
        if stderr:
            lines.append(f"stderr: {stderr[:500]}")
        return "\n".join(lines)

    if exit_code == 0 and not stdout and not summary:
        lines.append("命令执行成功，但无输出。")
        return "\n".join(lines)

    lines.append(f"exit_code: {exit_code}")

    # Tool-specific summaries
    if tool == "kubectl":
        lines.extend(_summarize_kubectl(stdout, stderr))
    elif tool == "promql":
        lines.extend(_summarize_promql(stdout, summary))
    elif tool == "logql":
        lines.extend(_summarize_logql(stdout, summary))

    if stderr and exit_code != 0:
        lines.append(f"\nstderr (关键): {stderr[:300]}")

    return "\n".join(lines)


def _summarize_kubectl(stdout: str, stderr: str) -> list[str]:
    """提取 kubectl 输出的关键信息。"""
    observations = []

    if not stdout:
        return observations

    lines_out = stdout.split("\n")

    # 检测表格式输出 (kubectl get ...)
    if any("NAME" in l and ("READY" in l or "STATUS" in l) for l in lines_out[:5]):
        # 统计资源状态
        total = 0
        ready_count = 0
        running_count = 0
        pending_count = 0
        crash_count = 0
        not_ready = []

        for line in lines_out[1:]:  # skip header
            line = line.strip()
            if not line:
                continue
            total += 1
            fields = line.split()
            if len(fields) < 2:
                continue

            # 检查状态列 (不同资源状态列位置可能不同)
            line_lower = line.lower()
            if "running" in line_lower and "crashloopbackoff" not in line_lower:
                running_count += 1
            if "crashloopbackoff" in line_lower:
                crash_count += 1
            if "pending" in line_lower:
                pending_count += 1
            if "error" in line_lower or "imagepullbackoff" in line_lower or "err" in line_lower:
                not_ready.append(fields[0] if fields else "?")

            # 检查 READY 列 (如 1/1)
            for f in fields:
                if re.match(r'^\d+/\d+$', f):
                    parts = f.split("/")
                    if parts[0] == parts[1]:
                        ready_count += 1
                    break

        observations.append(f"总资源数: {total}")
        if running_count:
            observations.append(f"Running: {running_count}")
        if ready_count:
            observations.append(f"Ready: {ready_count}")
        if crash_count:
            observations.append(f"CrashLoopBackOff: {crash_count}")
        if pending_count:
            observations.append(f"Pending: {pending_count}")
        if not_ready:
            observations.append(f"异常资源: {', '.join(not_ready[:5])}")

    # 检测 describe 输出
    if "Events:" in stdout or "Conditions:" in stdout or "State:" in stdout:
        # Extract key state
        state_match = re.search(r'State:\s+(.*)', stdout)
        if state_match:
            observations.append(f"Pod 状态: {state_match.group(1).strip()[:120]}")

        # Extract key events (last few)
        event_section = stdout.rfind("Events:")
        if event_section >= 0:
            events_part = stdout[event_section:]
            event_lines = [l.strip() for l in events_part.split("\n") if l.strip() and not l.startswith("Events")]
            if event_lines:
                observations.append("最近事件:")
                for ev in event_lines[-5:]:
                    observations.append(f"  - {ev[:200]}")

        # Extract conditions
        conditions = re.findall(r'(\w+)\s+(True|False)\s+(\w+)', stdout)
        for cond_type, status, reason in conditions[-5:]:
            observations.append(f"  Condition {cond_type}: {status} ({reason})")

    # 检测 logs 输出
    if any(kw in stdout.lower() for kw in ["panic", "error", "fatal", "traceback", "exception"]):
        error_lines = [l for l in lines_out if
                       any(kw in l.lower() for kw in ["panic", "error", "fatal", "traceback", "exception"])]
        observations.append(f"发现 {len(error_lines)} 条错误/异常日志行")
        for el in error_lines[:3]:
            observations.append(f"  - {el[:200]}")

    # 默认：显示前几行
    if not observations:
        preview = "\n".join(l for l in lines_out[:8] if l.strip())
        observations.append(f"输出预览 ({len(lines_out)} 行):\n{preview[:800]}")

    return observations


def _summarize_promql(stdout: str, summary: dict) -> list[str]:
    """提取 PromQL 查询结果的关键信息。"""
    observations = []

    if summary:
        result_type = summary.get("resultType", "")
        series_count = summary.get("series_count", 0)
        top_values = summary.get("top_values", [])

        observations.append(f"结果类型: {result_type}")
        observations.append(f"时间序列数: {series_count}")

        if series_count == 0:
            observations.append("⚠ 查询无结果 —— 可能指标不存在或 label 不匹配")

        for i, tv in enumerate(top_values[:5]):
            metric = tv.get("metric", {})
            value = tv.get("value", tv.get("last", []))
            metric_str = ", ".join(f"{k}={v}" for k, v in metric.items())
            val_str = f"{value}" if value else "N/A"
            observations.append(f"  [{i + 1}] {{{metric_str}}} = {val_str}")
    else:
        observations.append(f"PromQL 响应: {stdout[:500]}")

    return observations


def _summarize_logql(stdout: str, summary: dict) -> list[str]:
    """提取 LogQL 查询结果的关键信息。"""
    observations = []

    if summary:
        streams = summary.get("streams", 0)
        total_entries = summary.get("total_entries", 0)
        top_keywords = summary.get("top_error_keywords", [])

        observations.append(f"日志流数: {streams}")
        observations.append(f"总日志条数: {total_entries}")

        if total_entries == 0:
            observations.append("⚠ 无匹配日志 —— 可能时间范围内该关键字无记录")

        if top_keywords:
            kw_str = ", ".join(f"{k['keyword']}({k['count']})" for k in top_keywords[:5])
            observations.append(f"高频关键词: {kw_str}")
    else:
        observations.append(f"LogQL 响应: {stdout[:500]}")

    return observations
