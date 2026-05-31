"""POST /v1/chat/react —— ReAct 自主诊断模式，SSE 流式返回每轮 Think/Act/Observe。"""

import logging
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Session, Message, Step, Policy as PolicyModel, ReactTrace
from app.schemas import ReactChatRequest
from app.core.policy import Policy
from app.core.react_loop import ReactLoopContext, react_loop, _now_ts
from app.core.sections import fill_placeholders
from app.llm.local import LocalRuleBasedProvider
from app.llm.registry import get_provider

logger = logging.getLogger(__name__)

router = APIRouter()

_SYSTEM_PROMPT_PATH = os.path.join(os.path.dirname(__file__), "..", "system_prompt.txt")
with open(_SYSTEM_PROMPT_PATH, "r", encoding="utf-8") as f:
    SYSTEM_PROMPT = f.read()


def _sanitize_error(e: Exception) -> str:
    msg = str(e)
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

    sess = Session(alert_context=context, status="active")
    db.add(sess)
    await db.flush()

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
    return [{"role": m.role, "content": m.content} for m in result.scalars().all()]


async def _get_policy(db: AsyncSession, session_id: str) -> Policy:
    result = await db.execute(select(PolicyModel).where(PolicyModel.session_id == session_id))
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


@router.post("/v1/chat/react")
async def chat_react(req: ReactChatRequest, db: AsyncSession = Depends(get_db)):
    """ReAct 自主诊断模式 —— SSE 流式返回诊断过程。

    每轮迭代产出事件:
      loop_start → iteration_start → thought → action → step_start
      → step_result → observation → post_check → iteration_end
      → ... (循环) → resolved | escalation → loop_end
    """
    # 1. 获取或创建 session
    sess = await _get_or_create_session(db, req.session_id, req.context)
    if sess.status != "active":
        raise HTTPException(400, f"Session 状态为 '{sess.status}'，无法处理新消息")

    # 2. 保存用户消息
    user_msg = Message(session_id=sess.id, role="user", content=req.message)
    db.add(user_msg)
    await db.commit()

    # 3. 获取 provider 和 policy
    try:
        provider = await get_provider(sess.id, db, sess.llm_config)
    except Exception as e:
        logger.warning("Provider init failed for session=%s: %s", sess.id, e)
        provider = LocalRuleBasedProvider()

    policy = await _get_policy(db, sess.id)

    # 4. 构建上下文
    loop_ctx = ReactLoopContext(
        session_id=sess.id,
        provider=provider,
        policy=policy,
        context=req.context,
        max_iterations=req.max_iterations,
        auto_approve_read=req.auto_approve_read,
    )

    # 5. 流式返回 SSE
    async def event_generator():
        try:
            async for sse_event in react_loop(loop_ctx, req.message, db):
                yield sse_event
        except Exception as e:
            logger.error("ReAct loop crashed for session=%s: %s", sess.id, e, exc_info=True)
            import json
            yield f"event: error\ndata: {json.dumps({'message': f'ReAct 循环异常: {e}', 'ts': _now_ts()}, ensure_ascii=False)}\n\n"

        # ── 循环结束后的 DB 持久化 ──
        await _persist_react_results(db, sess, req, loop_ctx)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def _persist_react_results(
    db: AsyncSession,
    sess: Session,
    req: ReactChatRequest,
    loop_ctx: ReactLoopContext,
):
    """将 ReAct 循环结果持久化到数据库。"""
    try:
        # 1. 保存最终报告为 agent message
        if loop_ctx.final_report:
            final = loop_ctx.final_report
            agent_msg = Message(
                session_id=sess.id,
                role="agent",
                content=final["full_response"],
                sections=final["sections"],
            )
            db.add(agent_msg)
            await db.flush()

            # 保存 steps
            ctx = req.context
            for ps in final["steps"]:
                ps["cmd"] = fill_placeholders(ps.get("cmd", ""), ctx)
                ps["query"] = fill_placeholders(ps.get("query", ""), ctx)
                step = Step(
                    session_id=sess.id,
                    message_id=agent_msg.id,
                    step_number=ps.get("step_number", 0),
                    type=ps.get("type", "read"),
                    tool=ps.get("tool", "kubectl"),
                    risk=ps.get("risk", "low"),
                    scope=ps.get("scope", ""),
                    cmd=ps.get("cmd", ""),
                    query=ps.get("query", ""),
                    success_criteria=ps.get("success_criteria", ""),
                    requires_approval=ps.get("requires_approval", True),
                    rollback=ps.get("rollback", "none"),
                    status="pending",
                )
                db.add(step)

        # 2. 保存 trace 记录
        for entry in loop_ctx.trace:
            action = entry.get("action") or {}
            trace = ReactTrace(
                session_id=sess.id,
                iteration=entry["iteration"],
                thought=entry.get("thought", ""),
                action_type=action.get("type"),
                action_tool=action.get("tool"),
                action_cmd=action.get("cmd"),
                action_query=action.get("query"),
                action_risk=action.get("risk"),
                exit_code=entry.get("exit_code"),
                stdout_snippet=entry.get("stdout_snippet", ""),
                stderr_snippet=entry.get("stderr_snippet", ""),
                observation_summary=entry.get("observation_summary", ""),
                decision=entry.get("decision", "continue"),
            )
            db.add(trace)

        sess.updated_at = datetime.now(timezone.utc)
        await db.commit()

    except Exception as e:
        logger.error("Failed to persist ReAct results for session=%s: %s", sess.id, e, exc_info=True)
        await db.rollback()


@router.get("/v1/react/traces/{session_id}")
async def get_react_traces(session_id: str, db: AsyncSession = Depends(get_db)):
    """获取指定 session 的 ReAct 诊断链路追踪。"""
    result = await db.execute(
        select(ReactTrace)
        .where(ReactTrace.session_id == session_id)
        .order_by(ReactTrace.iteration)
    )
    traces = result.scalars().all()

    return {
        "session_id": session_id,
        "total_iterations": len(traces),
        "traces": [
            {
                "iteration": t.iteration,
                "thought": t.thought,
                "action": {
                    "type": t.action_type,
                    "tool": t.action_tool,
                    "cmd": t.action_cmd,
                    "query": t.action_query,
                    "risk": t.action_risk,
                } if t.action_type else None,
                "exit_code": t.exit_code,
                "stdout_snippet": t.stdout_snippet,
                "stderr_snippet": t.stderr_snippet,
                "observation_summary": t.observation_summary,
                "decision": t.decision,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in traces
        ],
    }
