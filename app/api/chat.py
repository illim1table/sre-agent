"""POST /v1/chat —— 输入告警/上下文，调用 LLM 产出 A-H 并解析 steps。"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Session, Message, Step, Policy as PolicyModel
from app.schemas import ChatRequest, ChatResponse, SectionSchema, StepSchema
from app.core.policy import Policy
from app.core.sections import parse_sections, parse_steps, fill_placeholders
from app.llm.local import LocalRuleBasedProvider
from app.llm.registry import get_provider

router = APIRouter()

# 加载 SYSTEM_PROMPT.txt
import os
_SYSTEM_PROMPT_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "SYSTEM_PROMPT.txt")
with open(_SYSTEM_PROMPT_PATH, "r", encoding="utf-8") as f:
    SYSTEM_PROMPT = f.read()


def _sanitize_error(e: Exception) -> str:
    """返回可安全展示给用户的错误信息（不含 key 等敏感数据）。"""
    msg = str(e)
    # 截断过长消息
    if len(msg) > 200:
        msg = msg[:200] + "..."
    return msg


async def _get_or_create_session(db: AsyncSession, session_id: str | None, context: dict) -> Session:
    if session_id:
        result = await db.execute(select(Session).where(Session.id == session_id))
        sess = result.scalar_one_or_none()
        if sess:
            sess.updated_at = datetime.now(timezone.utc)
            return sess

    sess = Session(
        alert_context=context,
        status="active",
    )
    db.add(sess)
    await db.flush()

    # 创建默认策略
    policy = PolicyModel(session_id=sess.id)
    db.add(policy)
    await db.flush()

    return sess


async def _get_history_messages(db: AsyncSession, session_id: str) -> list[dict]:
    result = await db.execute(
        select(Message)
        .where(Message.session_id == session_id)
        .order_by(Message.created_at)
    )
    msgs = result.scalars().all()
    return [{"role": m.role, "content": m.content} for m in msgs]


async def _get_policy(db: AsyncSession, session_id: str) -> Policy:
    result = await db.execute(
        select(PolicyModel).where(PolicyModel.session_id == session_id)
    )
    p = result.scalar_one_or_none()
    if not p:
        return Policy()
    return Policy.from_dict({
        "allowed_actions": p.allowed_actions,
        "forbidden_actions": p.forbidden_actions,
        "max_blast_radius": p.max_blast_radius,
        "change_window": p.change_window,
        "approval_required": p.approval_required,
        "dry_run_preferred": p.dry_run_preferred,
    })


@router.post("/v1/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, db: AsyncSession = Depends(get_db)):
    # 1. 获取或创建 session
    sess = await _get_or_create_session(db, req.session_id, req.context)
    if sess.status != "active":
        raise HTTPException(400, f"Session 状态为 '{sess.status}'，无法处理新消息")

    # 2. 保存用户消息
    user_msg = Message(session_id=sess.id, role="user", content=req.message)
    db.add(user_msg)
    await db.flush()

    # 3. 获取历史消息和策略
    history = await _get_history_messages(db, sess.id)
    policy = await _get_policy(db, sess.id)

    # 4. 调用 LLM 生成 A-H 响应（失败时回退到 local provider）
    provider = await get_provider(sess.id, db, sess.llm_config)
    try:
        full_response = await provider.generate(
            messages=history,
            policy=policy.to_dict(),
            context=req.context,
            system_prompt=SYSTEM_PROMPT,
        )
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(
            "Provider '%s' failed for session=%s, falling back to local: %s",
            (sess.llm_config or {}).get("provider", "local"), sess.id, e
        )
        fallback = LocalRuleBasedProvider()
        full_response = await fallback.generate(
            messages=history,
            policy=policy.to_dict(),
            context=req.context,
            system_prompt=SYSTEM_PROMPT,
        )
        fallback_notice = (
            f"[系统提示：已回退到 local provider，原因：{_sanitize_error(e)}]\n\n"
        )
        full_response = fallback_notice + full_response

    # 5. 解析 A-H 段
    sections = parse_sections(full_response)

    # 6. 解析 H 段中的 [STEP n]
    h_text = sections.get("H", "")
    parsed_steps = parse_steps(h_text)

    # 6a. 去重：查询已有 steps，跳过相同 cmd/query 的步骤
    existing_steps_result = await db.execute(
        select(Step).where(Step.session_id == sess.id)
    )
    existing_steps = existing_steps_result.scalars().all()
    existing_keys = set()
    for es in existing_steps:
        key = (es.cmd or "").strip() or (es.query or "").strip()
        if key:
            existing_keys.add(key)

    deduped_steps = []
    for ps in parsed_steps:
        key = (ps.get("cmd", "") or "").strip() or (ps.get("query", "") or "").strip()
        if key and key in existing_keys:
            continue
        deduped_steps.append(ps)
    parsed_steps = deduped_steps

    # 7. 保存 Agent 消息
    agent_msg = Message(
        session_id=sess.id,
        role="agent",
        content=full_response,
        sections=sections,
    )
    db.add(agent_msg)
    await db.flush()

    # 8. 填充占位符并保存 steps
    for ps in parsed_steps:
        ps["cmd"] = fill_placeholders(ps.get("cmd", ""), req.context)
        ps["query"] = fill_placeholders(ps.get("query", ""), req.context)

    step_schemas = []
    for ps in parsed_steps:
        step = Step(
            session_id=sess.id,
            message_id=agent_msg.id,
            step_number=ps["step_number"],
            type=ps["type"],
            tool=ps["tool"],
            risk=ps["risk"],
            scope=ps.get("scope", ""),
            cmd=ps.get("cmd", ""),
            query=ps.get("query", ""),
            success_criteria=ps.get("success_criteria", ""),
            requires_approval=ps.get("requires_approval", True),
            rollback=ps.get("rollback", "none"),
            status="pending",
        )
        db.add(step)
        step_schemas.append(StepSchema(
            step_number=ps["step_number"],
            type=ps["type"],
            tool=ps["tool"],
            risk=ps["risk"],
            scope=ps.get("scope", ""),
            cmd=ps.get("cmd"),
            query=ps.get("query"),
            success_criteria=ps.get("success_criteria", ""),
            requires_approval=ps.get("requires_approval", True),
            rollback=ps.get("rollback", "none"),
            status="pending",
            result=None,
        ))

    await db.commit()

    return ChatResponse(
        session_id=sess.id,
        full_response=full_response,
        sections=SectionSchema(
            A=sections.get("A", ""),
            B=sections.get("B", ""),
            C=sections.get("C", ""),
            D=sections.get("D", ""),
            E=sections.get("E", ""),
            F=sections.get("F", ""),
            G=sections.get("G", ""),
            H=sections.get("H", ""),
        ),
        steps=step_schemas,
    )
