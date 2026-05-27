"""POST /v1/llm/config + GET /v1/llm/config —— Session 级 LLM 提供方配置。"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Session
from app.schemas import LLMConfigRequest, LLMConfigResponse
from app.llm.registry import set_session_config, get_memory_config

router = APIRouter()


@router.post("/v1/llm/config", response_model=LLMConfigResponse)
async def set_llm_config(req: LLMConfigRequest, db: AsyncSession = Depends(get_db)):
    """为指定 session 设置 LLM 配置。

    provider/base_url/model 持久化到 SQLite。
    api_key 仅在服务端内存中保存，不落盘，不返回给前端。
    """
    # 1. 查找 session
    result = await db.execute(select(Session).where(Session.id == req.session_id))
    sess = result.scalar_one_or_none()
    if not sess:
        raise HTTPException(404, f"Session {req.session_id} 不存在")

    # 2. 更新 DB（只持久化 provider/base_url/model，不保存 api_key）
    sess.llm_config = {
        "provider": req.provider,
        "base_url": req.base_url,
        "model": req.model,
    }

    # 3. 更新内存（api_key + 刷新缓存）
    set_session_config(req.session_id, {
        "provider": req.provider,
        "base_url": req.base_url,
        "model": req.model,
        "api_key": req.api_key or "",
    })

    await db.commit()

    mem = get_memory_config(req.session_id)
    return LLMConfigResponse(
        session_id=req.session_id,
        provider=req.provider,
        base_url=req.base_url,
        model=req.model,
        has_api_key=mem["has_api_key"],
    )


@router.get("/v1/llm/config", response_model=LLMConfigResponse)
async def get_llm_config(session_id: str, db: AsyncSession = Depends(get_db)):
    """查询 session 当前的 LLM 配置（绝不返回 api_key）。"""
    result = await db.execute(select(Session).where(Session.id == session_id))
    sess = result.scalar_one_or_none()
    if not sess:
        raise HTTPException(404, f"Session {session_id} 不存在")

    config = sess.llm_config or {}
    mem = get_memory_config(session_id)

    return LLMConfigResponse(
        session_id=session_id,
        provider=config.get("provider", "local"),
        base_url=config.get("base_url", ""),
        model=config.get("model", ""),
        has_api_key=mem["has_api_key"],
    )
