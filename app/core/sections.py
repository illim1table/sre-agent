"""
A-H 段解析器和 [STEP n] 提取器。
"""

from __future__ import annotations

import re
from typing import Optional


def fill_placeholders(text: str, context: dict) -> str:
    """根据 chat context 填充 cmd/query 中的占位符。

    context 中的可用字段: namespace, environment, ingress_ns
    占位符映射:
      <your-namespace> / <ns>  → namespace 或 environment
      <your-ingress-ns>        → ingress_ns
    """
    ns = context.get("namespace") or context.get("environment") or ""
    ingress_ns = context.get("ingress_ns") or ""

    mapping = {}
    if ns:
        mapping["<your-namespace>"] = ns
        mapping["<ns>"] = ns
    if ingress_ns:
        mapping["<your-ingress-ns>"] = ingress_ns
        mapping["<ingress-ns>"] = ingress_ns

    for placeholder, value in mapping.items():
        text = text.replace(placeholder, value)

    return text


def parse_sections(text: str) -> dict[str, str]:
    """
    将 LLM 输出的 A-H 段解析为 dict。
    用正则匹配 "A. xxx" / "B. xxx" 等段标题。
    """
    section_labels = list("ABCDEFGH")
    result: dict[str, str] = {label: "" for label in section_labels}

    # 用正则会匹配所有段标题位置
    pattern = r'\n(?=[A-H]\.\s)'
    parts = re.split(pattern, text)

    current_section = None
    for part in parts:
        part = part.strip()
        if not part:
            continue
        m = re.match(r'([A-H])\.\s+(.*)', part, re.DOTALL)
        if m:
            label = m.group(1)
            content = m.group(2).strip()
            result[label] = content
            current_section = label
        elif current_section:
            result[current_section] += "\n" + part

    return result


def parse_steps(text: str) -> list[dict]:
    """
    从 H 段文本中提取 [STEP n] 块，返回结构化 step 列表。

    支持的格式:
    [STEP 1] type=read tool=kubectl risk=low scope=...
      cmd: ...
      query: ...
      success_criteria: ...
      requires_approval: true|false
      rollback: ...
    """
    steps = []
    # 匹配每个 [STEP n] 块
    step_blocks = re.split(r'\n(?=\[STEP \d+\])', text)

    for block in step_blocks:
        block = block.strip()
        if not block:
            continue

        m = re.match(
            r'\[STEP (\d+)\]\s+type=(\S+)\s+tool=(\S+)\s+risk=(\S+)\s+scope=(.*)',
            block
        )
        if not m:
            continue

        step = {
            "step_number": int(m.group(1)),
            "type": m.group(2),
            "tool": m.group(3),
            "risk": m.group(4),
            "scope": m.group(5).strip(),
        }

        # 提取各字段
        def _extract(field: str) -> Optional[str]:
            pattern = rf'{field}:\s*(.*?)(?=\n\s+\w+:\s|\n\[STEP|\Z)'
            found = re.search(pattern, block, re.DOTALL)
            if found:
                return found.group(1).strip()
            return None

        step["cmd"] = _extract("cmd") or ""
        step["query"] = _extract("query") or ""
        step["success_criteria"] = _extract("success_criteria") or ""
        ra = _extract("requires_approval")
        step["requires_approval"] = (ra or "true").lower() == "true"
        step["rollback"] = _extract("rollback") or "none"

        steps.append(step)

    return steps
