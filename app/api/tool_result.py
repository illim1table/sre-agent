"""POST /v1/tool_result —— 接收工具执行输出并回灌，驱动下一轮诊断。"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Session, Message, Step, Policy as PolicyModel
from app.schemas import ToolResultRequest, ToolResultResponse, ChatResponse, SectionSchema, StepSchema
from app.core.policy import Policy
from app.core.sections import parse_sections, parse_steps, fill_placeholders
from app.core.executor import generate_post_check
from app.llm.local import LocalRuleBasedProvider
from app.llm.registry import get_provider

router = APIRouter()

import os
_SYSTEM_PROMPT_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "SYSTEM_PROMPT.txt")
with open(_SYSTEM_PROMPT_PATH, "r", encoding="utf-8") as f:
    SYSTEM_PROMPT = f.read()


def _sanitize_error(e: Exception) -> str:
    msg = str(e)
    if len(msg) > 200:
        msg = msg[:200] + "..."
    return msg


@router.post("/v1/tool_result", response_model=ToolResultResponse)
async def tool_result(req: ToolResultRequest, db: AsyncSession = Depends(get_db)):
    # 1. 查找 session
    result = await db.execute(select(Session).where(Session.id == req.session_id))
    sess = result.scalar_one_or_none()
    if not sess:
        raise HTTPException(404, f"Session {req.session_id} 不存在")

    # 2. 查找对应 step
    step_result = await db.execute(
        select(Step).where(
            Step.session_id == req.session_id,
            Step.step_number == req.step,
        )
    )
    step = step_result.scalar_one_or_none()
    if not step:
        raise HTTPException(404, f"Step {req.step} 不存在")

    # 3. 保存执行结果
    step.result = {
        "exit_code": req.exit_code,
        "stdout": req.stdout,
        "stderr": req.stderr,
        "received_at": datetime.now(timezone.utc).isoformat(),
    }
    step.status = "completed" if req.exit_code == 0 else "failed"

    # 4. 生成 post_check 事件
    post_check = generate_post_check(
        {"step_number": req.step},
        checks=[{
            "name": "exit_code_check",
            "ok": req.exit_code == 0,
            "detail": f"exit_code={req.exit_code}" + (f" stderr={req.stderr[:100]}" if req.stderr else ""),
        }],
        decision="continue" if req.exit_code == 0 else "rollback",
    )

    # 5. 收集所有已完成的 tool results 用于下一轮
    all_steps_result = await db.execute(
        select(Step)
        .where(Step.session_id == req.session_id)
        .order_by(Step.step_number)
    )
    all_steps = all_steps_result.scalars().all()
    tool_results = [
        {
            "step": s.step_number,
            "exit_code": (s.result or {}).get("exit_code", "?"),
            "stdout": (s.result or {}).get("stdout", ""),
            "stderr": (s.result or {}).get("stderr", ""),
            "stdout_snippet": ((s.result or {}).get("stdout", "") or "")[:500],
            "stderr_snippet": ((s.result or {}).get("stderr", "") or "")[:200],
        }
        for s in all_steps
        if s.result is not None and s.status in ("completed", "failed")
    ]

    # 6. 获取历史消息
    msgs_result = await db.execute(
        select(Message)
        .where(Message.session_id == req.session_id)
        .order_by(Message.created_at)
    )
    msgs = msgs_result.scalars().all()
    history = [{"role": m.role, "content": m.content} for m in msgs]

    # 7. 获取策略
    p_result = await db.execute(
        select(PolicyModel).where(PolicyModel.session_id == req.session_id)
    )
    p = p_result.scalar_one_or_none()
    policy = Policy.from_dict({
        "allowed_actions": p.allowed_actions if p else ["read"],
        "forbidden_actions": p.forbidden_actions if p else [],
        "max_blast_radius": p.max_blast_radius if p else "single-deployment",
        "change_window": p.change_window if p else False,
        "approval_required": p.approval_required if p else [],
        "dry_run_preferred": p.dry_run_preferred if p else True,
    })

    # 8. 调用 LLM 生成下一轮诊断（失败时回退到 local provider）
    provider = await get_provider(sess.id, db, sess.llm_config)
    try:
        next_response = await provider.generate_next_round(
            messages=history,
            policy=policy.to_dict(),
            context=sess.alert_context or {},
            tool_results=tool_results,
            system_prompt=SYSTEM_PROMPT,
        )
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(
            "Provider '%s' failed for session=%s, falling back to local: %s",
            (sess.llm_config or {}).get("provider", "local"), sess.id, e
        )
        fallback = LocalRuleBasedProvider()
        next_response = await fallback.generate_next_round(
            messages=history,
            policy=policy.to_dict(),
            context=sess.alert_context or {},
            tool_results=tool_results,
            system_prompt=SYSTEM_PROMPT,
        )
        fallback_notice = (
            f"[系统提示：已回退到 local provider，原因：{_sanitize_error(e)}]\n\n"
        )
        next_response = fallback_notice + next_response

    # 9. 解析 LLM 响应、保存 agent 消息和新 steps
    sections = parse_sections(next_response)
    h_text = sections.get("H", "")
    parsed_steps = parse_steps(h_text)

    # 9a. 去重：查询已有 steps，跳过相同 cmd/query 的步骤
    existing_keys = set()
    for s in all_steps:
        key = (s.cmd or "").strip() or (s.query or "").strip()
        if key:
            existing_keys.add(key)

    deduped_steps = []
    for ps in parsed_steps:
        key = (ps.get("cmd", "") or "").strip() or (ps.get("query", "") or "").strip()
        if key and key in existing_keys:
            continue
        deduped_steps.append(ps)
    parsed_steps = deduped_steps

    chat_resp = None
    if parsed_steps:
        agent_msg = Message(
            session_id=sess.id,
            role="agent",
            content=next_response,
            sections=sections,
        )
        db.add(agent_msg)
        await db.flush()

        # 填充占位符
        ctx = sess.alert_context or {}
        for ps in parsed_steps:
            ps["cmd"] = fill_placeholders(ps.get("cmd", ""), ctx)
            ps["query"] = fill_placeholders(ps.get("query", ""), ctx)

        new_step_schemas = []
        for ps in parsed_steps:
            new_step = Step(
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
            db.add(new_step)
            new_step_schemas.append(StepSchema(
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

        chat_resp = ChatResponse(
            session_id=sess.id,
            full_response=next_response,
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
            steps=new_step_schemas,
        )

    await db.commit()

    return ToolResultResponse(
        session_id=req.session_id,
        step=req.step,
        acknowledged=True,
        next_round=chat_resp,
        observation=f"Step {req.step} 结果已记录。post_check: {post_check['decision']}",
    )
