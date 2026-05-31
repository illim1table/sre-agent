import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Column, String, Text, Boolean, DateTime, Integer, ForeignKey, JSON
)
from sqlalchemy.orm import DeclarativeBase, relationship


class Base(DeclarativeBase):
    pass


def _now():
    return datetime.now(timezone.utc)


def _uuid():
    return str(uuid.uuid4())


class Session(Base):
    __tablename__ = "sessions"

    id = Column(String, primary_key=True, default=_uuid)
    status = Column(String, default="active")  # active | paused | aborted
    ticket = Column(String, nullable=True)
    alert_context = Column(JSON, default=dict)
    llm_config = Column(JSON, default=dict)  # {provider, base_url, model} — 不包含 api_key
    created_at = Column(DateTime(timezone=True), default=_now)
    updated_at = Column(DateTime(timezone=True), default=_now, onupdate=_now)

    messages = relationship("Message", back_populates="session", order_by="Message.created_at")
    steps = relationship("Step", back_populates="session", order_by="Step.step_number")
    policy = relationship("Policy", back_populates="session", uselist=False)


class Policy(Base):
    __tablename__ = "policies"

    id = Column(String, primary_key=True, default=_uuid)
    session_id = Column(String, ForeignKey("sessions.id"), unique=True, nullable=False)
    allowed_actions = Column(JSON, default=lambda: ["read"])
    forbidden_actions = Column(JSON, default=lambda: [
        "delete_pod", "drain", "delete_pvc", "delete_pv", "delete_namespace"
    ])
    max_blast_radius = Column(String, default="single-deployment")
    change_window = Column(Boolean, default=False)
    approval_required = Column(JSON, default=lambda: [
        "scale", "rollout_restart", "rollout_undo", "patch", "apply",
        "cordon", "drain", "delete", "restart"
    ])
    dry_run_preferred = Column(Boolean, default=True)

    session = relationship("Session", back_populates="policy")


class Message(Base):
    __tablename__ = "messages"

    id = Column(String, primary_key=True, default=_uuid)
    session_id = Column(String, ForeignKey("sessions.id"), nullable=False)
    role = Column(String, nullable=False)  # user | agent | system
    content = Column(Text, default="")
    sections = Column(JSON, nullable=True)  # parsed A-H sections
    created_at = Column(DateTime(timezone=True), default=_now)

    session = relationship("Session", back_populates="messages")


class Step(Base):
    __tablename__ = "steps"

    id = Column(String, primary_key=True, default=_uuid)
    session_id = Column(String, ForeignKey("sessions.id"), nullable=False)
    message_id = Column(String, ForeignKey("messages.id"), nullable=True)
    step_number = Column(Integer, nullable=False)
    type = Column(String, nullable=False)  # read | write
    tool = Column(String, nullable=False)  # kubectl | promql | logql
    risk = Column(String, nullable=False)  # low | medium | high
    scope = Column(String, default="")
    cmd = Column(Text, nullable=True)
    query = Column(Text, nullable=True)
    success_criteria = Column(Text, default="")
    requires_approval = Column(Boolean, default=True)
    rollback = Column(Text, default="none")
    status = Column(String, default="pending")  # pending|approved|rejected|executing|completed|failed
    result = Column(JSON, nullable=True)  # execution result (stdout/stderr/exit_code)
    created_at = Column(DateTime(timezone=True), default=_now)

    session = relationship("Session", back_populates="steps")


class ReactTrace(Base):
    """ReAct loop 中每一次 Think → Act → Observe 迭代的完整记录。"""
    __tablename__ = "react_traces"

    id = Column(String, primary_key=True, default=_uuid)
    session_id = Column(String, ForeignKey("sessions.id"), nullable=False)
    iteration = Column(Integer, nullable=False)
    thought = Column(Text, default="")
    action_type = Column(String, nullable=True)  # read | write | null (terminal)
    action_tool = Column(String, nullable=True)  # kubectl | promql | logql | null
    action_cmd = Column(Text, nullable=True)
    action_query = Column(Text, nullable=True)
    action_risk = Column(String, nullable=True)  # low | medium | high
    exit_code = Column(Integer, nullable=True)
    stdout_snippet = Column(Text, default="")
    stderr_snippet = Column(Text, default="")
    observation_summary = Column(Text, default="")
    decision = Column(String, nullable=True)  # continue | escalate | resolved
    created_at = Column(DateTime(timezone=True), default=_now)
