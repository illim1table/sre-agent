"""
ReAct 输出解析器 —— 将 LLM 的 Thought/Decision 文本响应解析为结构化数据。

v0.4.0: ACTION 解析已移除（改为 function calling 原生调用）。
        仅保留 THOUGHT 和 DECISION 文本解析。

LLM 输出格式:
  THOUGHT: <reasoning>

Terminal states:
  DECISION: RESOLVED
  ...A-H report follows...

  DECISION: ESCALATE
  REASON: <why>
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class ReactThought:
    reasoning: str = ""


@dataclass
class ReactAction:
    tool: str = ""       # kubectl | promql | logql
    type: str = "read"   # read | write
    risk: str = "low"    # low | medium | high
    cmd: str = ""        # kubectl command
    query: str = ""      # PromQL / LogQL query
    scope: str = ""      # namespace or resource scope
    reasoning: str = ""  # why this action

    def to_dict(self) -> dict:
        return {
            "tool": self.tool,
            "type": self.type,
            "risk": self.risk,
            "cmd": self.cmd,
            "query": self.query,
            "scope": self.scope,
        }


@dataclass
class ReactDecision:
    type: str = ""       # resolved | escalate
    reason: str = ""
    confidence: str = ""  # low | medium | high
    final_report: str = ""  # A-H report (when resolved)
    action_needed: str = ""  # what human needs to do (when escalate)
    risk: str = ""


@dataclass
class ReactOutput:
    thought: ReactThought = field(default_factory=ReactThought)
    action: ReactAction | None = None
    decision: ReactDecision | None = None
    raw: str = ""

    @property
    def is_terminal(self) -> bool:
        return self.decision is not None

    @property
    def is_resolved(self) -> bool:
        return self.decision is not None and self.decision.type == "resolved"

    @property
    def is_escalated(self) -> bool:
        return self.decision is not None and self.decision.type == "escalate"


def parse_react_output(text: str) -> ReactOutput:
    """Parse LLM output into structured ReactOutput."""
    output = ReactOutput(raw=text)

    # Extract THOUGHT section
    thought_match = re.search(
        r'THOUGHT:\s*\n?(.*?)(?=\n(?:ACTION|DECISION):|\Z)',
        text, re.DOTALL | re.IGNORECASE
    )
    if thought_match:
        output.thought = ReactThought(reasoning=thought_match.group(1).strip())

    # Check for DECISION (terminal state)
    decision_match = re.search(
        r'DECISION:\s*(\w+)\s*\n?(.*?)(?=\nTHOUGHT:|\Z)',
        text, re.DOTALL | re.IGNORECASE
    )
    if decision_match:
        dec_type = decision_match.group(1).strip().lower()
        dec_body = decision_match.group(2).strip()

        decision = ReactDecision(type=dec_type)

        if dec_type == "resolved":
            confidence = re.search(r'CONFIDENCE:\s*(\w+)', dec_body, re.IGNORECASE)
            if confidence:
                decision.confidence = confidence.group(1).strip().lower()
            # The rest is the A-H final report
            report_start = max(
                dec_body.find("\nA. "),
                dec_body.find("\nA) "),
            )
            if report_start >= 0:
                decision.final_report = dec_body[report_start:].strip()
            else:
                decision.final_report = dec_body

        elif dec_type == "escalate":
            reason = re.search(r'REASON:\s*(.*?)(?=\n(?:ACTION_NEEDED|RISK|ROLLBACK|CONFIDENCE):|\Z)',
                              dec_body, re.DOTALL | re.IGNORECASE)
            if reason:
                decision.reason = reason.group(1).strip()
            action_needed = re.search(r'ACTION_NEEDED:\s*(.*?)(?=\n(?:RISK|ROLLBACK|CONFIDENCE):|\Z)',
                                      dec_body, re.DOTALL | re.IGNORECASE)
            if action_needed:
                decision.action_needed = action_needed.group(1).strip()
            risk = re.search(r'RISK:\s*(\w+)', dec_body, re.IGNORECASE)
            if risk:
                decision.risk = risk.group(1).strip().lower()

        output.decision = decision
        return output

    # 无 DECISION 也无 ACTION → 仅 THOUGHT
    return output
