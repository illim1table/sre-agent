"""POST /v1/command —— 处理 /approve /reject /abort /pause /resume /policy 命令。"""

import json
import logging
import traceback
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Session, Step, Policy as PolicyModel
from app.schemas import CommandRequest, CommandResponse, StepSchema
from app.core.policy import Policy
from app.core.parser import parse_command
from app.config import EXECUTION_ENABLED
from app.core.executor import (
    build_execution_manifest,
    execute_step,
    generate_post_check,
    generate_result_event,
    generate_start_event,
    validate_and_build_plan,
)

logger = logging.getLogger(__name__)

router = APIRouter()


async def _get_session(db: AsyncSession, session_id: str) -> Session:
    result = await db.execute(select(Session).where(Session.id == session_id))
    sess = result.scalar_one_or_none()
    if not sess:
        raise HTTPException(404, f"Session {session_id} 不存在")
    return sess


async def _get_policy(db: AsyncSession, session_id: str) -> tuple[Policy, PolicyModel]:
    result = await db.execute(
        select(PolicyModel).where(PolicyModel.session_id == session_id)
    )
    p = result.scalar_one_or_none()
    if not p:
        p = PolicyModel(session_id=session_id)
        db.add(p)
        await db.flush()
    return Policy.from_dict({
        "allowed_actions": p.allowed_actions,
        "forbidden_actions": p.forbidden_actions,
        "max_blast_radius": p.max_blast_radius,
        "change_window": p.change_window,
        "approval_required": p.approval_required,
        "dry_run_preferred": p.dry_run_preferred,
    }), p


async def _get_pending_steps(db: AsyncSession, session_id: str) -> list[Step]:
    result = await db.execute(
        select(Step)
        .where(Step.session_id == session_id, Step.status == "pending")
        .order_by(Step.step_number)
    )
    return list(result.scalars().all())


async def _get_steps_by_numbers(db: AsyncSession, session_id: str, numbers: list[int]) -> list[Step]:
    result = await db.execute(
        select(Step)
        .where(Step.session_id == session_id, Step.step_number.in_(numbers))
        .order_by(Step.step_number)
    )
    return list(result.scalars().all())


async def _handle_approve(sess: Session, parsed, db: AsyncSession) -> CommandResponse:
    """处理 /approve 命令的核心逻辑。"""

    # 获取待审批的 steps
    if not parsed.steps:
        pending_steps = await _get_pending_steps(db, sess.id)
    else:
        pending_steps = await _get_steps_by_numbers(db, sess.id, parsed.steps)

    if not pending_steps:
        raise HTTPException(400, "没有找到待审批的步骤")

    policy_obj, _ = await _get_policy(db, sess.id)

    # 转为 dict（安全处理 None 值）
    step_dicts = []
    for s in pending_steps:
        step_dicts.append({
            "step_number": s.step_number,
            "type": s.type or "read",
            "tool": s.tool or "kubectl",
            "risk": s.risk or "low",
            "scope": s.scope or "",
            "cmd": s.cmd or "",
            "query": s.query or "",
            "success_criteria": s.success_criteria or "",
            "requires_approval": s.requires_approval if s.requires_approval is not None else True,
            "rollback": s.rollback or "none",
            "status": s.status or "pending",
        })

    # 策略校验
    validated_steps, plan = validate_and_build_plan(
        step_dicts, policy_obj,
        ticket=parsed.ticket,
        dry_run_override=parsed.dry_run,
    )

    # 更新 DB 中的 step 状态
    for vs in validated_steps:
        result = await db.execute(
            select(Step).where(
                Step.session_id == sess.id,
                Step.step_number == vs["step_number"],
            )
        )
        step_row = result.scalar_one_or_none()
        if step_row:
            step_row.status = vs.get("status", "approved")
            if parsed.ticket:
                step_row.result = {"ticket": parsed.ticket}

    await db.commit()

    # 生成 JSON Lines 事件
    events = []
    executed_count = 0
    need_human_count = 0

    for vs in validated_steps:
        if vs.get("status") == "blocked":
            continue

        step_number = vs.get("step_number", 0)
        events.append(generate_start_event(vs, ticket=parsed.ticket))

        if EXECUTION_ENABLED:
            exec_result = await execute_step(vs, timeout_override=None)
            exit_code = exec_result.get("exit_code", -1)
            stdout = exec_result.get("stdout", "")
            stderr = exec_result.get("stderr", "")
            error = exec_result.get("error", "")
            summary = exec_result.get("summary", {})

            observations = []
            if error and exit_code != 0:
                observations.append(f"执行异常: {error}")
            elif exit_code == 0:
                observations.append("执行成功")
                if summary:
                    observations.append(f"摘要: {json.dumps(summary, ensure_ascii=False)}")
            else:
                observations.append(f"命令返回非零退出码: {exit_code}")

            next_action = "continue" if exit_code == 0 else "need_human"
            events.append(generate_result_event(
                vs, exit_code=exit_code, stdout=stdout, stderr=stderr,
                observations=observations, next_action=next_action,
            ))
            events.append(generate_post_check(
                vs,
                checks=[{"name": "exit_code", "ok": exit_code == 0}],
                decision=next_action,
            ))

            # 持久化执行结果
            result = await db.execute(
                select(Step).where(
                    Step.session_id == sess.id,
                    Step.step_number == step_number,
                )
            )
            step_row = result.scalar_one_or_none()
            if step_row:
                step_row.status = "completed" if exit_code == 0 else "failed"
                step_row.result = {
                    "exit_code": exit_code,
                    "stdout": stdout,
                    "stderr": stderr,
                    "error": error,
                    "summary": summary,
                    "executed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }

            executed_count += 1
        else:
            events.append(generate_result_event(
                vs,
                exit_code=-1,
                stdout="",
                stderr="",
                observations=["等待人工执行 —— EXECUTION_ENABLED=false 或本地环境无 kubectl/Prometheus/Loki 访问权限"],
                next_action="need_human",
            ))
            events.append(generate_post_check(vs, decision="need_human"))
            need_human_count += 1

    # 构建待人工执行清单
    manifest = build_execution_manifest(validated_steps, ticket=parsed.ticket)
    if executed_count > 0:
        manifest = (
            f"[自动执行] 已完成 {executed_count} 个步骤的真实执行。\n"
            f"[待人工] {need_human_count} 个步骤需人工处理。\n\n"
            + manifest
        )

    # 从 DB 重新读取 steps 以获取最新的 result
    step_schemas = []
    for vs in validated_steps:
        db_step_result = await db.execute(
            select(Step).where(
                Step.session_id == sess.id,
                Step.step_number == vs["step_number"],
            )
        )
        db_step = db_step_result.scalar_one_or_none()
        step_schemas.append(StepSchema(
            step_number=vs["step_number"],
            type=vs.get("type", "read"),
            tool=vs.get("tool", "kubectl"),
            risk=vs.get("risk", "low"),
            scope=vs.get("scope", ""),
            cmd=vs.get("cmd"),
            query=vs.get("query"),
            success_criteria=vs.get("success_criteria", ""),
            requires_approval=vs.get("requires_approval", True),
            rollback=vs.get("rollback", "none"),
            status=vs.get("status", "approved"),
            result=db_step.result if db_step else None,
        ))

    return CommandResponse(
        session_id=sess.id,
        action="approve",
        parsed={
            "steps": parsed.steps or "all",
            "ticket": parsed.ticket,
            "reason": parsed.reason,
            "dry_run": parsed.dry_run,
        },
        execution_plan=step_schemas,
        events=events,
        message=manifest,
    )


@router.post("/v1/command", response_model=CommandResponse)
async def handle_command(req: CommandRequest, db: AsyncSession = Depends(get_db)):
    sess = await _get_session(db, req.session_id)
    parsed = parse_command(req.command)

    # ── /pause ──
    if parsed.action == "pause":
        if sess.status != "active":
            raise HTTPException(400, f"无法暂停：当前状态为 '{sess.status}'")
        sess.status = "paused"
        await db.commit()
        return CommandResponse(
            session_id=sess.id,
            action="pause",
            message="Session 已暂停。使用 /resume 恢复。",
        )

    # ── /resume ──
    if parsed.action == "resume":
        if sess.status != "paused":
            raise HTTPException(400, f"无法恢复：当前状态为 '{sess.status}'")
        sess.status = "active"
        await db.commit()
        return CommandResponse(
            session_id=sess.id,
            action="resume",
            message="Session 已恢复。",
        )

    # ── /abort ──
    if parsed.action == "abort":
        sess.status = "aborted"
        await db.commit()
        return CommandResponse(
            session_id=sess.id,
            action="abort",
            parsed={"reason": parsed.reason},
            message=f"Session 已终止。原因: {parsed.reason or '用户主动终止'}",
        )

    # ── /policy show ──
    if parsed.action == "policy_show":
        policy, _ = await _get_policy(db, sess.id)
        return CommandResponse(
            session_id=sess.id,
            action="policy_show",
            parsed=policy.to_dict(),
            message=f"当前策略：{policy.to_dict()}",
        )

    # ── /policy set ──
    if parsed.action == "policy_set":
        policy_obj, policy_row = await _get_policy(db, sess.id)
        try:
            policy_obj.set_field(parsed.policy_key, parsed.policy_value)
        except ValueError as e:
            raise HTTPException(400, str(e))

        # 持久化
        policy_row.allowed_actions = policy_obj.allowed_actions
        policy_row.forbidden_actions = policy_obj.forbidden_actions
        policy_row.max_blast_radius = policy_obj.max_blast_radius
        policy_row.change_window = policy_obj.change_window
        policy_row.approval_required = policy_obj.approval_required
        policy_row.dry_run_preferred = policy_obj.dry_run_preferred
        await db.commit()

        return CommandResponse(
            session_id=sess.id,
            action="policy_set",
            parsed={parsed.policy_key: parsed.policy_value},
            message=f"策略已更新: {parsed.policy_key} = {parsed.policy_value}",
        )

    # ── /approve ──
    if parsed.action == "approve":
        try:
            return await _handle_approve(sess, parsed, db)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(
                "Unhandled error in /approve for session=%s: %s\n%s",
                sess.id, e, traceback.format_exc()
            )
            raise HTTPException(500, f"审批失败: {e}")

    # ── /reject ──
    if parsed.action == "reject":
        if not parsed.steps:
            # steps=all
            pending_steps = await _get_pending_steps(db, sess.id)
        else:
            pending_steps = await _get_steps_by_numbers(db, sess.id, parsed.steps)

        for s in pending_steps:
            s.status = "rejected"
            s.result = {"reject_reason": parsed.reason}

        await db.commit()

        return CommandResponse(
            session_id=sess.id,
            action="reject",
            parsed={
                "steps": parsed.steps or "all",
                "reason": parsed.reason,
            },
            message=f"已拒绝步骤: {parsed.steps or 'all'}。原因: {parsed.reason or '用户拒绝'}",
        )

    raise HTTPException(400, f"未知操作: {parsed.action}")
