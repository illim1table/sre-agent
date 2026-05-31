from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


# ---- Request schemas ----

class ChatRequest(BaseModel):
    session_id: Optional[str] = None
    message: str
    context: dict = Field(default_factory=dict)


class CommandRequest(BaseModel):
    session_id: str
    command: str  # /approve steps=1,2 ticket=INC123 reason="..."
    context: dict = Field(default_factory=dict)


class ToolResultRequest(BaseModel):
    session_id: str
    step: int
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""


# ---- Response schemas ----

class StepSchema(BaseModel):
    step_number: int
    type: str
    tool: str
    risk: str
    scope: str
    cmd: Optional[str] = None
    query: Optional[str] = None
    success_criteria: str
    requires_approval: bool
    rollback: str
    status: str = "pending"
    result: Optional[dict] = None


class SectionSchema(BaseModel):
    A: str = ""  # 事件摘要
    B: str = ""  # 需要的最少补充信息
    C: str = ""  # 立即止血建议
    D: str = ""  # 证据采集计划
    E: str = ""  # 诊断决策树
    F: str = ""  # 根因候选
    G: str = ""  # 修复与改进
    H: str = ""  # 执行计划（原始文本）


class ChatResponse(BaseModel):
    session_id: str
    full_response: str
    sections: SectionSchema
    steps: list[StepSchema] = Field(default_factory=list)


class CommandResponse(BaseModel):
    session_id: str
    action: str  # approve | reject | abort | pause | resume | policy_set | policy_show
    parsed: dict = Field(default_factory=dict)
    execution_plan: list[StepSchema] = Field(default_factory=list)
    events: list[dict] = Field(default_factory=list)  # JSON Lines events
    message: str = ""


class ToolResultResponse(BaseModel):
    session_id: str
    step: int
    acknowledged: bool
    next_round: Optional[ChatResponse] = None  # LLM 产生的下一轮诊断
    observation: str = ""


# ── LLM Config schemas ──

class LLMConfigRequest(BaseModel):
    session_id: str
    provider: str = "local"        # local | deepseek | openai
    base_url: str = ""             # 可选，自定义 Base URL
    model: str = ""                # 模型名，如 deepseek-chat / gpt-4o-mini
    api_key: Optional[str] = None  # 可选，仅在服务端内存保存，不持久化


class LLMConfigResponse(BaseModel):
    session_id: str
    provider: str
    base_url: str
    model: str
    has_api_key: bool = False  # 仅告知 key 是否已设置，绝不返回 key 值


# ── ReAct Loop schemas ──

class ReactChatRequest(BaseModel):
    """ReAct 自主诊断模式请求。"""
    session_id: Optional[str] = None
    message: str
    context: dict = Field(default_factory=dict)
    max_iterations: int = Field(default=10, ge=1, le=30)
    auto_approve_read: bool = True  # 自动批准低风险只读步骤


class ReactTraceSchema(BaseModel):
    """单次 ReAct 迭代的完整记录。"""
    iteration: int
    thought: str = ""
    action: Optional[dict] = None  # {tool, type, risk, cmd, query}
    exit_code: Optional[int] = None
    stdout_snippet: str = ""
    stderr_snippet: str = ""
    observation_summary: str = ""
    decision: str = "continue"  # continue | escalate | resolved


class ReactLoopResponse(BaseModel):
    """ReAct 循环完成后的汇总响应。"""
    session_id: str
    total_iterations: int
    decision: str  # resolved | escalated | max_iterations
    final_report: Optional[ChatResponse] = None
    trace: list[ReactTraceSchema] = Field(default_factory=list)
    message: str = ""
