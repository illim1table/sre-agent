"""
策略引擎 —— 根据 SYSTEM_PROMPT 第 3 节实现。

默认策略（最保守）：
  allowed_actions = ["read"]
  forbidden_actions = ["delete_pod","drain","delete_pvc","delete_pv","delete_namespace"]
  max_blast_radius = "single-deployment"
  change_window = false
  approval_required = ["scale","rollout_restart","rollout_undo","patch","apply","cordon","drain","delete","restart"]
  dry_run_preferred = true
"""

from dataclasses import dataclass, field


@dataclass
class Policy:
    allowed_actions: list[str] = field(default_factory=lambda: ["read"])
    forbidden_actions: list[str] = field(default_factory=lambda: [
        "delete_pod", "drain", "delete_pvc", "delete_pv", "delete_namespace"
    ])
    max_blast_radius: str = "single-deployment"
    change_window: bool = False
    approval_required: list[str] = field(default_factory=lambda: [
        "scale", "rollout_restart", "rollout_undo", "patch", "apply",
        "cordon", "drain", "delete", "restart"
    ])
    dry_run_preferred: bool = True

    # ── blast radius hierarchy ──
    BLAST_RADIUS_ORDER = {
        "single-pod": 1,
        "single-deployment": 2,
        "single-namespace": 3,
        "multi-namespace": 4,
        "cluster": 5,
    }

    def to_dict(self) -> dict:
        return {
            "allowed_actions": self.allowed_actions,
            "forbidden_actions": self.forbidden_actions,
            "max_blast_radius": self.max_blast_radius,
            "change_window": self.change_window,
            "approval_required": self.approval_required,
            "dry_run_preferred": self.dry_run_preferred,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Policy":
        return cls(
            allowed_actions=d.get("allowed_actions", ["read"]),
            forbidden_actions=d.get("forbidden_actions", [
                "delete_pod", "drain", "delete_pvc", "delete_pv", "delete_namespace"
            ]),
            max_blast_radius=d.get("max_blast_radius", "single-deployment"),
            change_window=d.get("change_window", False),
            approval_required=d.get("approval_required", [
                "scale", "rollout_restart", "rollout_undo", "patch", "apply",
                "cordon", "drain", "delete", "restart"
            ]),
            dry_run_preferred=d.get("dry_run_preferred", True),
        )

    def set_field(self, key: str, value: object) -> "Policy":
        if key == "allowed_actions":
            self.allowed_actions = _parse_list(value)
        elif key == "forbidden_actions":
            self.forbidden_actions = _parse_list(value)
        elif key == "max_blast_radius":
            val = str(value).strip().lower()
            if val not in self.BLAST_RADIUS_ORDER:
                raise ValueError(
                    f"无效 max_blast_radius: {val}。"
                    f"可选: {list(self.BLAST_RADIUS_ORDER.keys())}"
                )
            self.max_blast_radius = val
        elif key == "change_window":
            self.change_window = str(value).strip().lower() in ("true", "1", "yes")
        elif key == "approval_required":
            self.approval_required = _parse_list(value)
        elif key == "dry_run_preferred":
            self.dry_run_preferred = str(value).strip().lower() in ("true", "1", "yes")
        else:
            raise ValueError(f"未知 policy 字段: {key}")
        return self

    # ── validation ──

    def validate_step(self, step: dict) -> tuple[bool, str]:
        """
        根据 SYSTEM_PROMPT 第 3 节「策略强制校验」验证单个 step。
        返回 (is_valid, reason)。
        """
        step_type = step.get("type", "read")
        action = step.get("action", "read")

        if step_type == "write":
            # 动作必须在 allowed_actions 内
            if action not in self.allowed_actions:
                return False, (
                    f"动作 '{action}' 不在 allowed_actions 中 "
                    f"（当前: {self.allowed_actions}）"
                )
            # 动作不能在 forbidden_actions 内
            if action in self.forbidden_actions:
                return False, (
                    f"动作 '{action}' 在 forbidden_actions 中 "
                    f"（禁止: {self.forbidden_actions}）"
                )
            # scope 不得超过 max_blast_radius
            scope = step.get("scope", "")
            if not self._scope_within_radius(scope):
                return False, (
                    f"scope '{scope}' 超过 max_blast_radius "
                    f"（当前: {self.max_blast_radius}）"
                )
            # 必须提供 rollback
            rollback = step.get("rollback", "none")
            if not rollback or rollback.strip().lower() == "none":
                return False, (
                    "write 步骤必须提供有效 rollback 方案，"
                    "否则禁止执行。"
                )
            # change_window=false 时需额外提示
            if not self.change_window:
                # 记录风险提示但不禁执行（由用户审批层决定）
                pass

        return True, "ok"

    def _scope_within_radius(self, scope: str) -> bool:
        """检查 scope 是否在 max_blast_radius 允许范围内。"""
        max_level = self.BLAST_RADIUS_ORDER.get(self.max_blast_radius, 2)
        # 简化判断：从 scope 字符串提取范围级别
        scope_lower = scope.lower()
        if "cluster" in scope_lower or "all" in scope_lower:
            scope_level = 5
        elif "namespace" in scope_lower and "multi" not in scope_lower:
            scope_level = 3
        elif "deployment" in scope_lower or "deploy" in scope_lower:
            scope_level = 2
        elif "pod" in scope_lower:
            scope_level = 1
        else:
            scope_level = 2  # 默认保守
        return scope_level <= max_level


def _parse_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value]
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    return [str(value).strip()]
