"""Session 管理接口 —— 列表 / 详情 / 删除。"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models import Session, Message, Step, Policy as PolicyModel
from app.llm.registry import clear_session

router = APIRouter()


def _iso(ts: datetime | None) -> str | None:
    """将 datetime 转为 ISO 字符串，始终带 UTC 时区后缀。"""
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.isoformat()


@router.get("/v1/sessions")
async def list_sessions(db: AsyncSession = Depends(get_db)):
    """列出所有 session（摘要信息）"""
    result = await db.execute(
        select(Session).order_by(Session.updated_at.desc())
    )
    sessions = result.scalars().all()
    return {
        "sessions": [
            {
                "id": s.id,
                "status": s.status,
                "ticket": s.ticket,
                "alert_context": s.alert_context,
                "created_at": _iso(s.created_at),
                "updated_at": _iso(s.updated_at),
            }
            for s in sessions
        ]
    }


@router.get("/v1/sessions/{session_id}")
async def get_session_detail(session_id: str, db: AsyncSession = Depends(get_db)):
    """获取 session 完整历史：messages、steps、policy"""
    result = await db.execute(
        select(Session).where(Session.id == session_id)
    )
    sess = result.scalar_one_or_none()
    if not sess:
        raise HTTPException(404, f"Session {session_id} 不存在")

    # messages
    msg_result = await db.execute(
        select(Message)
        .where(Message.session_id == session_id)
        .order_by(Message.created_at)
    )
    messages = msg_result.scalars().all()

    # steps
    step_result = await db.execute(
        select(Step)
        .where(Step.session_id == session_id)
        .order_by(Step.step_number, Step.created_at)
    )
    steps = step_result.scalars().all()

    # policy
    pol_result = await db.execute(
        select(PolicyModel).where(PolicyModel.session_id == session_id)
    )
    policy = pol_result.scalar_one_or_none()

    return {
        "session": {
            "id": sess.id,
            "status": sess.status,
            "ticket": sess.ticket,
            "alert_context": sess.alert_context,
            "created_at": _iso(sess.created_at),
            "updated_at": _iso(sess.updated_at),
        },
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "sections": m.sections,
                "created_at": _iso(m.created_at),
            }
            for m in messages
        ],
        "steps": [
            {
                "id": s.id,
                "step_number": s.step_number,
                "type": s.type,
                "tool": s.tool,
                "risk": s.risk,
                "scope": s.scope,
                "cmd": s.cmd,
                "query": s.query,
                "success_criteria": s.success_criteria,
                "requires_approval": s.requires_approval,
                "rollback": s.rollback,
                "status": s.status,
                "result": s.result,
                "created_at": _iso(s.created_at),
            }
            for s in steps
        ],
        "policy": {
            "allowed_actions": policy.allowed_actions if policy else ["read"],
            "forbidden_actions": policy.forbidden_actions if policy else [],
            "max_blast_radius": policy.max_blast_radius if policy else "single-deployment",
            "change_window": policy.change_window if policy else False,
            "approval_required": policy.approval_required if policy else [],
            "dry_run_preferred": policy.dry_run_preferred if policy else True,
        },
    }


@router.delete("/v1/sessions/{session_id}")
async def delete_session(session_id: str, db: AsyncSession = Depends(get_db)):
    """删除 session 及其关联的 messages、steps、policy。"""
    sess_result = await db.execute(select(Session).where(Session.id == session_id))
    sess = sess_result.scalar_one_or_none()
    if not sess:
        raise HTTPException(404, f"Session {session_id} 不存在")

    # 删除关联数据（SQLAlchemy 未配置 cascade）
    await db.execute(delete(Step).where(Step.session_id == session_id))
    await db.execute(delete(Message).where(Message.session_id == session_id))
    await db.execute(delete(PolicyModel).where(PolicyModel.session_id == session_id))
    await db.delete(sess)

    # 清除内存中的 API key
    clear_session(session_id)

    await db.commit()
    return {"deleted": session_id}
