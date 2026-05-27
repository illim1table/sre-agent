"""
命令解析器 —— 解析结构化命令。

支持的命令格式（SYSTEM_PROMPT 第 4 节）：
  /approve steps=1,2         [/approve steps=1-3  /approve steps=all]
   可选: ticket=INC123 reason="..." ttl=30 dry_run=true|false
  /reject steps=1,2 reason="..."
  /reject steps=all reason="..."
  /abort reason="..."
  /pause
  /resume
  /policy set key=value
  /policy show
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class ParsedCommand:
    action: str  # approve | reject | abort | pause | resume | policy_set | policy_show
    steps: list[int] = field(default_factory=list)
    ticket: str = ""
    reason: str = ""
    ttl: int = 0
    dry_run: bool | None = None
    policy_key: str = ""
    policy_value: str = ""
    raw: str = ""


def parse_command(command: str) -> ParsedCommand:
    """
    解析用户输入的结构化命令。
    大小写不敏感（依据 SYSTEM_PROMPT 第 4 节）。
    """
    cmd = command.strip()
    cmd_lower = cmd.lower()

    if cmd_lower.startswith("/approve"):
        return _parse_approve(cmd)
    elif cmd_lower.startswith("/reject"):
        return _parse_reject(cmd)
    elif cmd_lower.startswith("/abort"):
        return _parse_abort(cmd)
    elif cmd_lower.startswith("/pause"):
        return ParsedCommand(action="pause", raw=cmd)
    elif cmd_lower.startswith("/resume"):
        return ParsedCommand(action="resume", raw=cmd)
    elif cmd_lower.startswith("/policy"):
        return _parse_policy(cmd)
    else:
        raise ValueError(
            f"无法识别的命令: {cmd}。"
            f"支持: /approve /reject /abort /pause /resume /policy"
        )


def _parse_steps(steps_str: str) -> list[int]:
    """解析 steps=1,2 或 steps=1-3 或 steps=all"""
    s = steps_str.strip().lower()
    if s == "all":
        return []  # 空列表表示 all
    steps = []
    for part in s.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            steps.extend(range(int(a.strip()), int(b.strip()) + 1))
        else:
            steps.append(int(part))
    return sorted(set(steps))


def _parse_approve(cmd: str) -> ParsedCommand:
    result = ParsedCommand(action="approve", raw=cmd)
    # 去掉 /approve 前缀
    rest = re.sub(r'^/\s*approve\s*', '', cmd, flags=re.IGNORECASE)

    # 提取 steps=
    m = re.search(r'steps\s*=\s*([^\s]+)', rest)
    if m:
        result.steps = _parse_steps(m.group(1))

    # 提取 ticket=
    m = re.search(r'ticket\s*=\s*([^\s]+)', rest)
    if m:
        result.ticket = m.group(1).strip()

    # 提取 reason="..."
    m = re.search(r'reason\s*=\s*"([^"]*)"', rest)
    if m:
        result.reason = m.group(1)

    # 提取 ttl=
    m = re.search(r'ttl\s*=\s*(\d+)', rest)
    if m:
        result.ttl = int(m.group(1))

    # 提取 dry_run=
    m = re.search(r'dry_run\s*=\s*(true|false)', rest, re.IGNORECASE)
    if m:
        result.dry_run = m.group(1).lower() == "true"

    return result


def _parse_reject(cmd: str) -> ParsedCommand:
    result = ParsedCommand(action="reject", raw=cmd)
    rest = re.sub(r'^/\s*reject\s*', '', cmd, flags=re.IGNORECASE)

    m = re.search(r'steps\s*=\s*([^\s]+)', rest)
    if m:
        result.steps = _parse_steps(m.group(1))

    m = re.search(r'reason\s*=\s*"([^"]*)"', rest)
    if m:
        result.reason = m.group(1)

    return result


def _parse_abort(cmd: str) -> ParsedCommand:
    result = ParsedCommand(action="abort", raw=cmd)
    rest = re.sub(r'^/\s*abort\s*', '', cmd, flags=re.IGNORECASE)

    m = re.search(r'reason\s*=\s*"([^"]*)"', rest)
    if m:
        result.reason = m.group(1)

    return result


def _parse_policy(cmd: str) -> ParsedCommand:
    rest = re.sub(r'^/\s*policy\s*', '', cmd, flags=re.IGNORECASE).strip()

    if rest.lower() == "show":
        return ParsedCommand(action="policy_show", raw=cmd)

    # /policy set key=value
    m = re.match(r'set\s+(\S+)\s*=\s*(.*)', rest, re.IGNORECASE)
    if m:
        return ParsedCommand(
            action="policy_set",
            policy_key=m.group(1).strip(),
            policy_value=m.group(2).strip().rstrip(","),
            raw=cmd,
        )

    raise ValueError(f"无法解析 policy 命令: {cmd}。格式: /policy set key=value 或 /policy show")
