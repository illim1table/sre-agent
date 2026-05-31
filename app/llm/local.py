"""
本地规则引擎 —— 无需外部 API key，根据告警关键词匹配模板生成 A-H 诊断计划。

替换为真实 LLM（Ollama / OpenAI / Claude）时：
  实现 LLMProvider 接口，将 generate() 委托给模型调用即可。
  generate() 入参已包含完整 system_prompt + 历史 messages + policy，
  真实模型只需照此 prompt 回复即可。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from app.llm.base import LLMProvider, LLMResponse

# ── alert type detection ──────────────────────────────────────────────

ALERT_PATTERNS = [
    ("5xx_high", [
        r"5\d{2}", r"502", r"503", r"504", r"5xx", r"internal server error",
        r"bad gateway", r"upstream.*(timeout|unreachable|error)",
        r"服务.*不可用", r"网关.*超时", r"上游.*失败",
    ]),
    ("latency_high", [
        r"p95", r"p99", r"latency", r"延迟", r"响应.*(慢|升高|变长)",
        r"timeout", r"超时", r"duration", r"耗时",
    ]),
    ("pod_crash", [
        r"crashloopbackoff", r"oomkilled", r"imagepullbackoff", r"oom",
        r"重启", r"restart", r"crash", r"pod.*(异常|挂掉|死|频繁)",
        r"out of memory", r"内存.*(耗尽|溢出)",
    ]),
    ("capacity", [
        r"pending", r"node.*not.*ready", r"hpa.*(fail|不|无法)",
        r"资源.*(耗尽|不足|紧张)", r"cpu.*(耗尽|满|高)", r"内存.*(耗尽|满|高)",
        r"磁盘.*(满|耗尽)", r"disk.*pressure", r"schedule.*fail",
        r"扩容", r"缩容", r"容量",
    ]),
    ("network_dns", [
        r"coredns", r"dns.*(异常|失败|超时)", r"网络.*(不通|超时|异常)",
        r"connect.*(refused|timeout|fail)", r"connection.*reset",
        r"服务.*(互通|不通)", r"ingress.*不通", r"endpoint.*(异常|空)",
        r"cni", r"iptables", r"丢包", r"重传",
    ]),
]


def detect_alert_type(message: str) -> str:
    lower = message.lower()
    scores = {}
    for atype, patterns in ALERT_PATTERNS:
        score = 0
        for p in patterns:
            if re.search(p, lower):
                score += 1
        if score > 0:
            scores[atype] = score
    if not scores:
        return "unknown"
    return max(scores, key=scores.get)


# ── template builders ─────────────────────────────────────────────────

def _step_block(n: int, type_: str, tool: str, risk: str, scope: str,
                cmd: str = "", query: str = "",
                success: str = "", rollback: str = "none",
                requires_approval: bool = True) -> str:
    lines = [
        f"[STEP {n}] type={type_} tool={tool} risk={risk} scope={scope}",
    ]
    if cmd:
        lines.append(f"  cmd: {cmd}")
    if query:
        lines.append(f"  query: {query}")
    lines.append(f"  success_criteria: {success}")
    lines.append(f"  requires_approval: {'true' if requires_approval else 'false'}")
    lines.append(f"  rollback: {rollback}")
    return "\n".join(lines)


def build_5xx_response(msg: str, context: dict) -> str:
    ns = context.get("namespace", "<your-namespace>")
    ingress_ns = context.get("ingress_ns", "ingress-nginx")

    return f"""A. 事件摘要
检测到 HTTP 5xx 异常升高告警。根据用户输入 "{msg[:80]}"，初步判断可能涉及 Ingress → upstream 链路故障、后端 Pod 不可用或超时。当前处于只读采集阶段，以下计划待审批后执行。

B. 我需要的最少补充信息
1. 告警发生的具体 namespace / service / ingress 名称（若已知请补充）
2. 告警时间范围（例如 "最近 15 分钟"）
3. 是否有近期的变更（deploy / configmap / ingress 变更）
4. 5xx 的具体状态码分布（502/503/504 占比）
5. 是否已有用户反馈或业务影响范围

C. 立即止血建议
1. 【低风险-需审批】若确认某 Deployment 刚发布且为根因 → 执行 rollout undo（风险：回滚到上一版本可能引入其他问题；回退：重新 rollout 到当前版本）
2. 【中风险-需审批】若上游服务全部不可用且有备用集群 → 切换流量到备用集群（风险：备用集群容量可能不足；回退：切回主集群）
3. 【最后手段-高审批门槛】仅在确认 Pod 全部异常且重启无效时 → 扩容替换实例

D. 证据采集计划（并行执行，全部只读）

# ---- kubectl 采集 ----
1. Ingress Controller 状态
   cmd: kubectl -n {ingress_ns} get pods -o wide
   预期: 所有 controller pod Running 且 READY n/n
   异常: Pod 非 Running、频繁重启、资源不足

2. 业务命名空间资源概览
   cmd: kubectl -n {ns} get deploy,rs,pods,svc,endpoints,ingress -o wide
   预期: 所有资源就绪，endpoints 有后端 IP
   异常: endpoints 为空、Pod NotReady、Deployment 副本不足

3. 最近事件
   cmd: kubectl -n {ns} get events --sort-by=.lastTimestamp | Select-Object -Last 80
   预期: 无 Unhealthy / Failed / Killing 事件
   异常: Liveness/Readiness probe failed、OOMKilled、FailedScheduling

4. Ingress Controller 最近日志
   cmd: kubectl -n {ingress_ns} logs -l app.kubernetes.io/name=ingress-nginx --since=15m --tail=200
   预期: 正常 access log，无大量 error
   异常: "upstream timed out"、"connect() failed"、"no live upstream"

# ---- PromQL 采集 ----
5. Ingress 5xx 速率
   query: sum(rate(nginx_ingress_controller_requests{{status=~"5.."}}[5m])) by (namespace, ingress)
   预期: 5xx 速率接近 0
   异常: 5xx 速率显著 > 0 或持续升高

6. Ingress 总请求量（对比基线）
   query: sum(rate(nginx_ingress_controller_requests[5m])) by (namespace, ingress)
   预期: 与基线一致
   异常: 请求量突增（可能是流量攻击或上游容量不足）

7. 上游服务延迟 P95
   query: histogram_quantile(0.95, sum(rate(nginx_ingress_controller_request_duration_seconds_bucket[5m])) by (le, namespace, ingress))
   预期: P95 < 500ms（根据业务调整）
   异常: P95 显著升高

8. Pod 重启次数
   query: sum(kube_pod_container_status_restarts_total{{namespace="{ns}"}}) by (pod)
   预期: 重启次数稳定
   异常: 近期重启次数突增

# ---- LogQL 采集 ----
9. Ingress 错误日志
   query: {{namespace="{ingress_ns}"}} |= "upstream timed out" or |= "connect() failed" or |= "no live upstream"
   预期: 无匹配或极少匹配
   异常: 大量匹配，定位具体 upstream

10. 业务 Pod 错误日志
    query: {{namespace="{ns}"}} |= "ERROR" or |= "FATAL" or |= "panic"
    预期: 无 ERROR/FATAL 级别日志
    异常: 近期 ERROR/FATAL 增多

E. 诊断决策树
IF 5xx 主要集中在 502/504 → 检查 upstream 可达性（endpoints、Pod Ready、svc 端口）→ 检查 Pod 资源与探活配置
IF 5xx 伴随延迟升高 → 检查下游服务慢查询/慢接口 → 检查连接池耗尽 → 检查 Node 资源压力
IF 5xx 突然出现且无延迟变化 → 优先怀疑近期变更（rollout/configmap/secret）→ 对比变更时间线
IF 5xx 仅在特定 ingress/host 出现 → 检查对应 ingress 配置 → 检查 TLS 证书 → 检查 backend service

F. 根因候选（按概率排序）
1. 【概率最高】上游 Pod 不可用或探活失败导致 endpoints 为空 → 需验证：endpoints 状态、Pod Ready 状态、Readiness Probe 配置
2. 【次高】近期变更（部署/配置）引入 Bug → 需验证：最近 rollout 时间、镜像变更、configmap 变更
3. 【可能】上游服务响应超时超过 Ingress proxy_read_timeout → 需验证：Ingress configmap 中的超时配置、后端服务实际响应时间
4. 【较低】Node 资源耗尽导致 Pod 被驱逐或性能下降 → 需验证：Node CPU/内存/磁盘使用率
5. 【备选】CoreDNS 异常导致服务发现失败 → 需验证：DNS 解析测试、CoreDNS Pod 状态

G. 修复与改进
短期修复：
  - 若为变更导致：执行 rollout undo，验证 5xx 恢复 → 验证指标：5xx 速率归零
  - 若为 Pod 探活失败：修复探活配置或扩容 → 验证指标：endpoints 恢复
  - 若为超时：调整 proxy_read_timeout 或优化后端接口 → 验证指标：P95 延迟回落
长期改进：
  - 完善变更回滚 SOP，确保可一键回滚
  - 增加 Pod 探活覆盖与告警
  - 设置 Ingress 5xx 的分级告警（按 namespace/ingress）
  - 定期演练故障切换流程

H. 人工审批后可执行的"执行计划"

{_step_block(1, "read", "kubectl", "low", f"ns:{ingress_ns}",
 cmd=f"kubectl -n {ingress_ns} get pods -o wide",
 success="所有 controller pod 状态 Running 且 READY",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(2, "read", "kubectl", "low", f"ns:{ns}",
 cmd=f"kubectl -n {ns} get deploy,rs,pods,svc,endpoints,ingress -o wide",
 success="所有资源就绪，endpoints 有后端地址",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(3, "read", "kubectl", "low", f"ns:{ns}",
 cmd=f"kubectl -n {ns} get events --sort-by=.lastTimestamp | Select-Object -Last 80",
 success="无 Unhealthy / Failed / Killing 事件",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(4, "read", "kubectl", "low", f"ns:{ingress_ns}",
 cmd=f"kubectl -n {ingress_ns} logs -l app.kubernetes.io/name=ingress-nginx --since=15m --tail=200",
 success="无大量 error / timeout 日志",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(5, "read", "promql", "low", f"ns:{ns}",
 query='sum(rate(nginx_ingress_controller_requests{status=~"5.."}[5m])) by (namespace, ingress)',
 success="5xx 速率接近 0 或处于基线水平",
 rollback="none（只读查询，无需回退）", requires_approval=True)}

{_step_block(6, "read", "promql", "low", f"ns:{ns}",
 query='histogram_quantile(0.95, sum(rate(nginx_ingress_controller_request_duration_seconds_bucket[5m])) by (le, namespace, ingress))',
 success="P95 < 500ms（或业务 SLA 范围内）",
 rollback="none（只读查询，无需回退）", requires_approval=True)}

{_step_block(7, "read", "logql", "low", f"ns:{ingress_ns}",
 query='{namespace="' + ingress_ns + '"} |= "upstream timed out" or |= "connect() failed" or |= "no live upstream"',
 success="无匹配或仅少量匹配",
 rollback="none（只读查询，无需回退）", requires_approval=True)}
"""


def build_latency_response(msg: str, context: dict) -> str:
    ns = context.get("namespace", "<your-namespace>")
    ingress_ns = context.get("ingress_ns", "ingress-nginx")

    return f"""A. 事件摘要
检测到服务延迟升高告警（P95/P99 上升）。延迟升高可能源于下游服务变慢、资源瓶颈、连接池耗尽或网络问题。当前仅分析，等待审批后采集证据。

B. 我需要的最少补充信息
1. 延迟升高的具体服务 / namespace / ingress
2. 时间范围与延迟量级（P95 从 Xms 升到 Yms）
3. 是否伴随 5xx 升高或超时
4. 近期是否有发布或配置变更
5. 延迟是全链路还是特定下游服务

C. 立即止血建议
1. 【低风险-需审批】若确认某下游服务慢查询 → 对该服务做 read-only 限流（风险：可能丢弃部分请求；回退：取消限流）
2. 【中风险-需审批】若有备用实例且确认瓶颈在单一服务 → 临时扩容（风险：资源消耗增加；回退：缩容回原规模）

D. 证据采集计划（并行执行，全部只读）

# ---- kubectl ----
1. 检查相关 Pod 资源使用
   cmd: kubectl -n {ns} top pods
   预期: CPU/内存均在 limit 范围内
   异常: 资源接近或达到 limit

2. 检查 HPA 状态
   cmd: kubectl -n {ns} get hpa
   预期: HPA 正常扩缩容
   异常: HPA 无法扩容或配置不当

# ---- PromQL ----
3. P95 延迟趋势（15m 窗口）
   query: histogram_quantile(0.95, sum(rate(nginx_ingress_controller_request_duration_seconds_bucket[5m])) by (le, namespace, ingress))
   预期: P95 在基线范围内
   异常: P95 持续升高

4. 请求量趋势
   query: sum(rate(nginx_ingress_controller_requests[5m])) by (namespace, ingress)
   预期: 请求量无异常波动
   异常: 请求量突增（流量冲击）

5. 上游连接数
   query: nginx_ingress_controller_nginx_process_connections{{namespace="{ingress_ns}"}}
   预期: 连接数 < limit
   异常: 连接数接近或达到上限

6. Node CPU/内存
   query: (1 - avg(rate(node_cpu_seconds_total{{mode="idle"}}[5m]))) * 100
   预期: CPU < 80%
   异常: CPU > 80% 或接近 100%

# ---- LogQL ----
7. 慢请求日志
   query: {{namespace="{ingress_ns}"}} |= "request_time" | JSON | request_time > 1
   预期: 无 >1s 的慢请求
   异常: 大量慢请求，分析 path 和 upstream

E. 诊断决策树
IF P95 升高且请求量同步升高 → 流量冲击 → 检查 HPA 是否生效 → 检查 Pod 资源余量
IF P95 升高但请求量不变 → 下游服务变慢 → 追踪具体慢接口 → 检查 DB/缓存/依赖服务
IF P95 升高且伴随 502/504 → upstream 超时 → 检查 proxy_read_timeout → 检查 Pod 探活
IF P95 仅特定 path 升高 → 该接口存在问题 → 分析 APM trace → 定位慢查询

F. 根因候选（按概率排序）
1. 【最高】下游服务响应变慢（DB 慢查询、缓存失效、依赖超时）
2. 【次高】流量突增超出容量（HPA 来不及扩容或已达上限）
3. 【可能】连接池/线程池耗尽导致排队
4. 【较低】Node 资源争抢（CPU throttle / 内存 swap）
5. 【备选】网络层面问题（CNI 延迟、跨 AZ 延迟）

G. 修复与改进
短期修复：扩容瓶颈服务、优化慢接口、调整 HPA 参数
长期改进：建立容量模型、实施全链路压测、优化连接池配置、增加分级超时

H. 人工审批后可执行的"执行计划"

{_step_block(1, "read", "kubectl", "low", f"ns:{ns}",
 cmd=f"kubectl -n {ns} top pods",
 success="所有 Pod CPU/内存使用在正常范围",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(2, "read", "kubectl", "low", f"ns:{ns}",
 cmd=f"kubectl -n {ns} get hpa",
 success="HPA 状态正常，当前副本数在 min/max 之间",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(3, "read", "promql", "low", f"ns:{ns}",
 query='histogram_quantile(0.95, sum(rate(nginx_ingress_controller_request_duration_seconds_bucket[5m])) by (le, namespace, ingress))',
 success="P95 在 SLA 范围内（< 500ms）",
 rollback="none（只读查询，无需回退）", requires_approval=True)}

{_step_block(4, "read", "promql", "low", f"ns:{ns}",
 query='sum(rate(nginx_ingress_controller_requests[5m])) by (namespace, ingress)',
 success="请求量无异常突增",
 rollback="none（只读查询，无需回退）", requires_approval=True)}

{_step_block(5, "read", "promql", "low", f"ns:{ingress_ns}",
 query='nginx_ingress_controller_nginx_process_connections{{namespace="{ingress_ns}"}}',
 success="连接数 < 上限的 80%",
 rollback="none（只读查询，无需回退）", requires_approval=True)}

{_step_block(6, "read", "logql", "low", f"ns:{ingress_ns}",
 query='{{namespace="' + ingress_ns + '"}} |= "request_time" | JSON | request_time > 1',
 success="无 >1s 的慢请求",
 rollback="none（只读查询，无需回退）", requires_approval=True)}
"""


def build_pod_crash_response(msg: str, context: dict) -> str:
    ns = context.get("namespace", "<your-namespace>")

    return f"""A. 事件摘要
检测到 Pod 异常告警（CrashLoopBackOff / OOMKilled / ImagePullBackOff / 高频重启）。Pod 异常直接影响服务可用性，需尽快定位根因并止血。

B. 我需要的最少补充信息
1. 具体 namespace / deployment / pod 名称
2. Crash 的时间范围和频率
3. 最近是否有镜像变更或配置变更
4. Pod 的资源 request/limit 配置
5. 是否有相关联的 HPA 或 PDB 配置

C. 立即止血建议
1. 【中风险-需审批】若为 CrashLoopBackOff 且确认新版本有问题 → rollout undo（风险：回滚版本可能也有问题；回退：重新部署修复版本）
2. 【中风险-需审批】若为 OOMKilled → 临时提高 memory limit（风险：Node 内存压力；回退：恢复原 limit）
3. 【高风险-需审批】若当前 Pod 全部异常且回滚无效 → 紧急扩容新实例（风险：消耗额外资源；回退：缩容）

D. 证据采集计划（并行执行，全部只读）

# ---- kubectl ----
1. Pod 详细状态
   cmd: kubectl -n {ns} describe pod <pod-name>
   预期: Pod Running，无 crash/oom 记录
   异常: CrashLoopBackOff、OOMKilled、ImagePullBackOff、Evicted

2. 最近事件
   cmd: kubectl -n {ns} get events --sort-by=.lastTimestamp | Select-Object -Last 80
   预期: 无 Failed/BackOff/OOM 事件
   异常: BackOff、OOMKilling、Failed、Unhealthy

3. Pod 日志（崩溃前）
   cmd: kubectl -n {ns} logs <pod-name> --previous --tail=200
   预期: 正常日志，无 panic/fatal
   异常: panic、fatal error、OOM、segfault

4. Deployment 变更历史
   cmd: kubectl -n {ns} rollout history deploy/<deploy-name>
   预期: 近期无异常变更
   异常: 最近一次 revision 对应崩溃开始时间

# ---- PromQL ----
5. Pod 重启速率
   query: sum(rate(kube_pod_container_status_restarts_total{{namespace="{ns}"}}[5m])) by (pod)
   预期: 重启速率接近 0
   异常: 重启速率突增

6. Pod 内存使用
   query: sum(container_memory_usage_bytes{{namespace="{ns}"}}) by (pod) / sum(kube_pod_container_resource_limits{{resource="memory",namespace="{ns}"}}) by (pod) * 100
   预期: 内存使用 < limit 的 80%
   异常: 内存使用接近或超过 100%（OOMKilled 风险）

7. Node 内存压力
   query: (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100
   预期: Node 内存使用 < 85%
   异常: Node 内存 > 90%（可能触发 eviction）

E. 诊断决策树
IF CrashLoopBackOff → 查看 Pod 日志和前一个实例日志 → 定位启动失败原因（配置错误/依赖不可用/端口冲突）
IF OOMKilled → 检查内存 limit/使用量 → 分析内存泄漏 → 考虑增大 limit 或修内存泄漏
IF ImagePullBackOff → 检查镜像名/标签/registry 可达性/imagePullSecrets
IF 频繁重启但未 crash → 检查 Liveness Probe 配置 → 检查 startupProbe → 检查资源 throttle

F. 根因候选（按概率排序）
1. 【最高】新版本代码存在 bug 导致 crash（查看日志 + 变更时间线）
2. 【次高】内存泄漏或内存 limit 过低（OOMKilled + 内存趋势）
3. 【可能】配置错误（ConfigMap/Secret 格式或缺失）
4. 【较低】依赖服务不可用（数据库/缓存连接失败）
5. 【备选】Node 资源耗尽导致 eviction

G. 修复与改进
短期修复：rollout undo / 增大 memory limit / 修复配置 / 修复镜像
长期改进：完善 pre-stop hook、增加 startup probe、建立金丝雀发布、监控 Pod 重启趋势

H. 人工审批后可执行的"执行计划"

{_step_block(1, "read", "kubectl", "low", f"ns:{ns}",
 cmd=f"kubectl -n {ns} describe pod <pod-name>",
 success="Pod Running，无 crash/oom/eviction 事件",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(2, "read", "kubectl", "low", f"ns:{ns}",
 cmd=f"kubectl -n {ns} get events --sort-by=.lastTimestamp | Select-Object -Last 80",
 success="无 BackOff / OOMKilling / Failed 事件",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(3, "read", "kubectl", "low", f"ns:{ns}",
 cmd=f"kubectl -n {ns} logs <pod-name> --previous --tail=200",
 success="日志无 panic / fatal / OOM 记录",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(4, "read", "kubectl", "low", f"ns:{ns}",
 cmd=f"kubectl -n {ns} rollout history deploy/<deploy-name>",
 success="最近变更与崩溃时间无关联",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(5, "read", "promql", "low", f"ns:{ns}",
 query='sum(rate(kube_pod_container_status_restarts_total{{namespace="{ns}"}}[5m])) by (pod)',
 success="重启速率接近 0",
 rollback="none（只读查询，无需回退）", requires_approval=True)}

{_step_block(6, "read", "promql", "low", f"ns:{ns}",
 query='sum(container_memory_usage_bytes{{namespace="{ns}"}}) by (pod) / sum(kube_pod_container_resource_limits{{resource="memory",namespace="{ns}"}}) by (pod) * 100',
 success="内存使用 < limit 的 80%",
 rollback="none（只读查询，无需回退）", requires_approval=True)}
"""


def build_capacity_response(msg: str, context: dict) -> str:
    ns = context.get("namespace", "<your-namespace>")
    return f"""A. 事件摘要
检测到调度与容量告警（Pod Pending / Node NotReady / 资源耗尽）。容量问题可能导致新 Pod 无法调度、现有 Pod 被驱逐，影响服务可用性。

B. 我需要的最少补充信息
1. 受影响 namespace/deployment/node
2. 集群节点数量和规格
3. 是否已触发 Node 驱逐或 Pod Pending
4. HPA / Cluster Autoscaler 配置情况
5. 近期是否有流量变化或批量任务

C. 立即止血建议
1. 【中风险-需审批】若 Node 资源紧张且有关键 Pod Pending → 手动 cordon 低优先级 Node 并驱逐非关键 Pod（风险：影响低优服务；回退：uncordon）
2. 【中风险-需审批】若为 HPA 未触发 → 手动扩容 deployment（风险：资源压力加剧；回退：缩容）

D. 证据采集计划（并行执行，全部只读）

# ---- kubectl ----
1. Node 状态
   cmd: kubectl get nodes -o wide
   预期: 所有 Node Ready、无资源压力标记
   异常: Node NotReady、MemoryPressure、DiskPressure

2. Pending Pod
   cmd: kubectl -n {ns} get pods --field-selector=status.phase=Pending
   预期: 无 Pending Pod
   异常: Pod 长时间 Pending

3. Node 资源
   cmd: kubectl top nodes
   预期: CPU/内存 < 80%
   异常: CPU/内存 > 85%

4. HPA 状态
   cmd: kubectl -n {ns} get hpa
   预期: HPA 正常、副本在 min/max 之间
   异常: 已达 max 副本但资源不足

# ---- PromQL ----
5. Node CPU
   query: (1 - avg(rate(node_cpu_seconds_total{{mode="idle"}}[5m])) by (node)) * 100
   预期: < 80%
   异常: > 85%

6. Node 内存使用率
   query: (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100
   预期: < 85%
   异常: > 90%

7. Pod Pending 数量
   query: sum(kube_pod_status_phase{{phase="Pending"}})
   预期: 0
   异常: > 0

E. 诊断决策树
IF Pod Pending → describe pod 看调度失败原因 → 资源不足/affinity/taint/toleration/PVC
IF Node NotReady → describe node 看 Conditions → kubelet/docker/磁盘/网络
IF HPA 无法扩容 → 检查 metrics-server → 检查 HPA 配置 → 检查资源 quota
IF 资源总体紧张 → 检查是否有异常大作业 → 检查 Node 是否需扩容

F. 根因候选（按概率排序）
1. 【最高】集群资源整体不足（Node 数量/规格不够）
2. 【次高】单个 Namespace 的 ResourceQuota 限制
3. 【可能】HPA 配置问题（metrics 不可用 / 阈值不当）
4. 【较低】个别 Node 故障导致调度倾斜
5. 【备选】PVC 无法绑定导致 Pod Pending

G. 修复与改进
短期修复：扩容 Node / 调整 ResourceQuota / 修复 HPA / 驱逐非关键 Pod
长期改进：实施 Cluster Autoscaler、容量规划、设置资源告警、定期容量巡检

H. 人工审批后可执行的"执行计划"

{_step_block(1, "read", "kubectl", "low", "ns:all",
 cmd="kubectl get nodes -o wide",
 success="所有 Node Ready，无资源压力标记",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(2, "read", "kubectl", "low", f"ns:{ns}",
 cmd=f"kubectl -n {ns} get pods --field-selector=status.phase=Pending",
 success="无 Pending Pod",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(3, "read", "kubectl", "low", "ns:all",
 cmd="kubectl top nodes",
 success="所有 Node CPU/内存 < 80%",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(4, "read", "promql", "low", "ns:all",
 query='(1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) by (node)) * 100',
 success="所有 Node CPU < 80%",
 rollback="none（只读查询，无需回退）", requires_approval=True)}

{_step_block(5, "read", "promql", "low", "ns:all",
 query='(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100',
 success="所有 Node 内存 < 85%",
 rollback="none（只读查询，无需回退）", requires_approval=True)}
"""


def build_network_response(msg: str, context: dict) -> str:
    ns = context.get("namespace", "<your-namespace>")
    ingress_ns = context.get("ingress_ns", "ingress-nginx")
    return f"""A. 事件摘要
检测到网络 / DNS 相关告警（CoreDNS 异常 / 服务互通失败 / Ingress 到 upstream 不通）。网络层故障影响范围大，需快速隔离问题域。

B. 我需要的最少补充信息
1. 具体的网络故障表现（DNS 解析失败 / 服务间调用超时 / 连接拒绝）
2. 涉及的 namespace 和服务
3. 是否有网络策略（NetworkPolicy）变更
4. CoreDNS 是否正常运行
5. 是否跨 AZ / 跨集群通信

C. 立即止血建议
1. 【低风险-需审批】若 DNS 异常 → 重启 CoreDNS Pod（风险：短暂 DNS 不可用；回退：等待 DNS 缓存恢复）
2. 【中风险-需审批】若为单 Node 网络故障 → cordon 该 Node（风险：Pod 重新调度；回退：uncordon）

D. 证据采集计划（并行执行，全部只读）

# ---- kubectl ----
1. CoreDNS 状态
   cmd: kubectl -n kube-system get pods -l k8s-app=kube-dns -o wide
   预期: 所有 CoreDNS Pod Running
   异常: Pod 非 Running 或频繁重启

2. 服务 endpoints
   cmd: kubectl -n {ns} get endpoints
   预期: 所有 svc 有后端地址
   异常: endpoints 为空

3. Ingress 状态
   cmd: kubectl -n {ingress_ns} describe pod <controller-pod>
   预期: 无网络相关错误
   异常: 网络错误日志

# ---- PromQL ----
4. CoreDNS 延迟
   query: sum(rate(coredns_dns_request_duration_seconds_sum[5m])) / sum(rate(coredns_dns_request_duration_seconds_count[5m]))
   预期: < 50ms
   异常: > 100ms

5. DNS 错误率
   query: sum(rate(coredns_dns_responses_total{{rcode!="NOERROR"}}[5m])) / sum(rate(coredns_dns_responses_total[5m])) * 100
   预期: < 1%
   异常: > 5%

# ---- LogQL ----
6. CoreDNS 错误日志
   query: {{namespace="kube-system",app="kube-dns"}} |= "ERROR" or |= "timeout" or |= "SERVFAIL"
   预期: 无错误日志
   异常: 大量 ERROR / SERVFAIL / timeout

E. 诊断决策树
IF DNS 解析失败 → 检查 CoreDNS Pod → 检查 CoreDNS configmap → 检查 upstream DNS
IF 服务间调用失败 → 检查 NetworkPolicy → 检查 svc endpoints → 测试 pod-to-pod 连通性
IF Ingress → upstream 不通 → 检查 endpoints → 检查 svc selector 匹配 → 检查 Pod Ready

F. 根因候选（按概率排序）
1. 【最高】CoreDNS 异常或过载
2. 【次高】NetworkPolicy 变更阻断流量
3. 【可能】Service selector 不匹配或 endpoints 为空
4. 【较低】CNI 插件故障
5. 【备选】Node 网络栈异常

G. 修复与改进
短期修复：重启 CoreDNS、修正 NetworkPolicy、修复 svc selector
长期改进：CoreDNS 高可用部署、NetworkPolicy 变更审批、mesh 可视化

H. 人工审批后可执行的"执行计划"

{_step_block(1, "read", "kubectl", "low", "ns:kube-system",
 cmd="kubectl -n kube-system get pods -l k8s-app=kube-dns -o wide",
 success="所有 CoreDNS Pod Running",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(2, "read", "kubectl", "low", f"ns:{ns}",
 cmd=f"kubectl -n {ns} get endpoints",
 success="所有 svc 有后端 IP",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(3, "read", "promql", "low", "ns:kube-system",
 query='sum(rate(coredns_dns_responses_total{rcode!="NOERROR"}[5m])) / sum(rate(coredns_dns_responses_total[5m])) * 100',
 success="DNS 错误率 < 1%",
 rollback="none（只读查询，无需回退）", requires_approval=True)}

{_step_block(4, "read", "logql", "low", "ns:kube-system",
 query='{namespace="kube-system",app="kube-dns"} |= "ERROR" or |= "SERVFAIL"',
 success="无 DNS 错误日志",
 rollback="none（只读查询，无需回退）", requires_approval=True)}
"""


def build_unknown_response(msg: str, context: dict) -> str:
    ingress_ns = context.get("ingress_ns", "ingress-nginx")
    return f"""A. 事件摘要
收到告警但无法自动分类。根据 SYSTEM_PROMPT 第 10 节，执行默认起手式——并行只读采集计划，覆盖 Ingress、CoreDNS、业务 Pod/Events、PromQL 和 LogQL。

B. 我需要的最少补充信息
1. 告警涉及的具体 namespace / service / deployment
2. 告警的时间范围和触发条件
3. 用户观察到的具体现象（5xx/延迟/重启/调度失败）
4. 近期是否有变更
5. 是否有 Grafana dashboard 链接或更多上下文

C. 立即止血建议
当前信息不足，无法给出止血建议。请先提供补充信息或审批以下采集计划。

D. 证据采集计划（并行执行，全部只读）

# ---- kubectl ----
1. Ingress Controller 状态
   cmd: kubectl -n {ingress_ns} get pods -o wide
2. CoreDNS 健康
   cmd: kubectl -n kube-system get pods -l k8s-app=kube-dns -o wide
3. 业务 Pod/Events（若未知 namespace，先执行第 7 步发现）
   cmd: kubectl get namespaces
   cmd: kubectl -n <ns> get deploy,rs,pods,svc,endpoints,ingress -o wide
   cmd: kubectl -n <ns> get events --sort-by=.lastTimestamp | Select-Object -Last 80

# ---- PromQL ----
4. 请求量与 5xx
   query: sum(rate(nginx_ingress_controller_requests[5m])) by (namespace, ingress)
   query: sum(rate(nginx_ingress_controller_requests{{status=~"5.."}}[5m])) by (namespace, ingress)
5. Pod 重启
   query: sum(kube_pod_container_status_restarts_total) by (namespace, pod)
6. Node 资源
   query: (1 - avg(rate(node_cpu_seconds_total{{mode="idle"}}[5m])) by (node)) * 100

# ---- LogQL ----
7. Ingress 超时错误
   query: {{namespace="{ingress_ns}"}} |= "upstream timed out" or |= "connect() failed" or |= "no live upstream"

E. 诊断决策树
IF 发现 5xx → 按 5xx 诊断流程（见告警类型 1）
IF 发现延迟升高 → 按延迟诊断流程（见告警类型 2）
IF 发现 Pod 异常 → 按 Pod 诊断流程（见告警类型 3）
IF 发现资源耗尽 → 按容量诊断流程（见告警类型 4）

F. 根因候选
当前信息不足，需采集证据后分析。

G. 修复与改进
待证据采集后给出。

H. 人工审批后可执行的"执行计划"

{_step_block(1, "read", "kubectl", "low", f"ns:{ingress_ns}",
 cmd=f"kubectl -n {ingress_ns} get pods -o wide",
 success="所有 controller pod Running",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(2, "read", "kubectl", "low", "ns:kube-system",
 cmd="kubectl -n kube-system get pods -l k8s-app=kube-dns -o wide",
 success="CoreDNS Pod 全部 Running",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(3, "read", "kubectl", "low", "ns:all",
 cmd="kubectl get namespaces",
 success="列出所有 namespace",
 rollback="none（只读命令，无需回退）", requires_approval=True)}

{_step_block(4, "read", "promql", "low", "ns:all",
 query='sum(rate(nginx_ingress_controller_requests{status=~"5.."}[5m])) by (namespace, ingress)',
 success="5xx 速率接近 0",
 rollback="none（只读查询，无需回退）", requires_approval=True)}

{_step_block(5, "read", "promql", "low", "ns:all",
 query='sum(kube_pod_container_status_restarts_total) by (namespace, pod)',
 success="无异常重启",
 rollback="none（只读查询，无需回退）", requires_approval=True)}

{_step_block(6, "read", "promql", "low", "ns:all",
 query='(1 - avg(rate(node_cpu_seconds_total{{mode="idle"}}[5m])) by (node)) * 100',
 success="所有 Node CPU < 80%",
 rollback="none（只读查询，无需回退）", requires_approval=True)}

{_step_block(7, "read", "logql", "low", f"ns:{ingress_ns}",
 query='{{namespace="' + ingress_ns + '"}} |= "upstream timed out" or |= "connect() failed" or |= "no live upstream"',
 success="无或极少匹配",
 rollback="none（只读查询，无需回退）", requires_approval=True)}
"""


RESPONSE_BUILDERS = {
    "5xx_high": build_5xx_response,
    "latency_high": build_latency_response,
    "pod_crash": build_pod_crash_response,
    "capacity": build_capacity_response,
    "network_dns": build_network_response,
    "unknown": build_unknown_response,
}


class LocalRuleBasedProvider(LLMProvider):
    """本地规则引擎，根据告警关键词匹配模板生成 A-H 结构化响应。"""

    def __init__(self):
        pass

    async def generate_react(
        self,
        messages: list[dict],
        policy: dict,
        context: dict,
        react_system_prompt: str,
        tools: list[dict] | None = None,
    ) -> LLMResponse:
        """Local provider 无法执行 ReAct 循环，直接返回 ESCALATE。"""
        return LLMResponse.from_content("""THOUGHT:
当前使用本地规则引擎（local provider），无法进行自主推理和迭代诊断。
本地引擎仅支持单次模板匹配，不支持 ReAct 自主循环模式。

DECISION: ESCALATE
REASON: Local rule-based provider does not support autonomous ReAct mode. Please switch to DeepSeek or OpenAI provider in LLM Settings.
ACTION_NEEDED: Configure a remote LLM provider (DeepSeek / OpenAI) in the LLM Settings tab and retry with autonomous mode.
RISK: low""")

    async def generate(
        self,
        messages: list[dict],
        policy: dict,
        context: dict,
        system_prompt: str,
    ) -> str:
        last_msg = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                last_msg = m.get("content", "")
                break

        alert_type = detect_alert_type(last_msg)
        builder = RESPONSE_BUILDERS.get(alert_type, build_unknown_response)
        return builder(last_msg, context)

    async def generate_next_round(
        self,
        messages: list[dict],
        policy: dict,
        context: dict,
        tool_results: list[dict],
        system_prompt: str,
    ) -> str:
        results_text = ""
        for tr in tool_results:
            results_text += (
                f"\n[STEP {tr['step']} 执行结果]\n"
                f"  exit_code: {tr.get('exit_code', '?')}\n"
                f"  stdout: {tr.get('stdout_snippet', tr.get('stdout', ''))[:500]}\n"
                f"  stderr: {tr.get('stderr_snippet', tr.get('stderr', ''))[:200]}\n"
            )

        last_msg = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                last_msg = m.get("content", "")
                break

        alert_type = detect_alert_type(last_msg)

        # Build a next-round response based on simulated analysis
        return f"""A. 事件摘要
已收到步骤执行结果（共 {len(tool_results)} 步），正在进行下一轮诊断分析。基于执行输出，以下为更新后的判断。

B. 我需要的最少补充信息
无（已从上一轮执行结果中获取关键数据）

C. 立即止血建议
（基于新证据更新中——请查看下方根因分析）

D. 证据分析结果
{results_text}

E. 诊断决策树
已基于执行结果缩小排查范围。具体建议见根因分析和执行计划。

F. 根因候选（更新）
基于执行结果重新评估中——主要线索指向已采集证据中的异常信号。

G. 修复与改进
待审批后给出具体修复方案。

H. 人工审批后可执行的"执行计划"

[STEP 1] type=read tool=kubectl risk=low scope=ns:<ns>
  cmd: kubectl -n <ns> describe pod <suspicious-pod>
  success_criteria: 确认 Pod 状态与事件
  requires_approval: true
  rollback: none（只读命令，无需回退）
"""
