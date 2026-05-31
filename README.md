# SRE Agent - Kubernetes 集群智能故障处理助手

基于 FastAPI 的 Agent HTTP 服务 + Web UI，实现 SRE 诊断与审批协议。

## 核心特性

- **双协议共存**：一次性 A-H 诊断报告 + ReAct 自主迭代循环
- **MCP Function Calling**：LLM 通过原生 `function_call` 调用 kubectl / PromQL / LogQL 工具，无需文本正则解析
- **双执行模式**：人工审批（`EXECUTION_ENABLED=false`） / 自动执行（`EXECUTION_ENABLED=true`）
- **策略引擎**：爆炸半径控制、操作白名单/黑名单、变更窗口审批
- **SSE 实时流**：ReAct 诊断过程通过 Server-Sent Events 实时推送 Think → Act → Observe 全过程

## 目录结构

```
├── run.py                             # 启动入口
├── requirements.txt
├── README.md
├── CLAUDE.md                          # Claude Code 项目指南
└── app/
    ├── main.py                        # FastAPI 入口 + /v1/healthz + 静态文件托管
    ├── config.py                      # 配置（含 EXECUTION_ENABLED 等 7 项）
    ├── database.py                    # SQLAlchemy async + aiosqlite
    ├── models.py                      # ORM: Session / Policy / Message / Step / ReactTrace
    ├── schemas.py                     # Pydantic 请求/响应模型
    ├── system_prompt.txt              # A-H 协议系统提示词
    ├── llm/
    │   ├── base.py                    # LLMProvider 抽象接口 + LLMResponse (支持 function calling)
    │   ├── local.py                   # 本地规则引擎（5 种告警模板）
    │   ├── deepseek.py                # DeepSeek Provider（OpenAI 兼容）
    │   ├── openai.py                  # OpenAI GPT Provider
    │   ├── _openai_compatible.py      # OpenAI-compatible HTTP 客户端（含 tool_calls 解析）
    │   └── registry.py                # Provider 注册中心 + API Key 内存管理
    ├── core/
    │   ├── tools.py                   # 🆕 MCP Tool 定义 + 注册表 + 执行分发
    │   ├── react_loop.py              # 🆕 ReAct Think→Act→Observe 循环引擎
    │   ├── react_parser.py            # 🆕 ReAct 输出解析器（THOUGHT / DECISION）
    │   ├── react_prompt.py            # 🆕 ReAct 专用 System Prompt + Observation 构建
    │   ├── observation.py             # 🆕 执行结果 → 人类可读观察文本
    │   ├── policy.py                  # 策略引擎
    │   ├── executor.py                # 步骤执行器（Kubectl / Prometheus / Loki 真实执行器）
    │   └── sections.py                # A-H 段解析 + [STEP n] 提取
    ├── api/
    │   ├── chat.py                    # POST /v1/chat（一次性 A-H 诊断）
    │   ├── react_chat.py              # 🆕 POST /v1/chat/react（ReAct SSE 流式诊断）
    │   ├── command.py                 # POST /v1/command（/approve 集成真实执行）
    │   ├── tool_result.py             # POST /v1/tool_result
    │   ├── sessions.py                # GET /v1/sessions, GET /v1/sessions/{id}
    │   └── llm_config.py              # POST/GET /v1/llm/config
    └── ui/
        ├── index.html                 # Web UI（Chat / Steps / Trace / Settings 四面板）
        ├── style.css
        └── app.js
```

## 快速启动

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 启动服务（默认：模板匹配 + 人工执行模式）
python run.py
# 服务运行在 http://localhost:8080
```

若需开启 ReAct 自主诊断 + 自动执行模式：

```bash
# Windows (PowerShell)
$env:EXECUTION_ENABLED = "true"
python run.py

# 然后在 Web UI → Settings → 执行模式 选择 "LLM 推理"
# 配置 LLM Provider（DeepSeek / OpenAI）
# 启用 ReAct 模式
```

## 两种诊断协议

### 1. A-H 一次性诊断（`POST /v1/chat`）

适用场景：本地规则引擎、简单告警分析。LLM 一次输出完整 A-H 结构化报告（事件摘要 → 证据采集 → 根因 → 执行计划）。

```
用户输入告警 → LLM 产出 A-H 报告 → 解析 [STEP n] → 审批 → 执行
```

### 2. ReAct 自主迭代诊断（`POST /v1/chat/react`）

适用场景：复杂故障、需要动态推理。Agent 通过 **MCP function calling** 自主调用工具，每轮 Think → Act → Observe，基于观察结果动态调整策略。

```
用户输入告警 → ReAct Loop 启动
  ├─ Round 1: THOUGHT → function_call("kubectl_execute", {command:"get pods"}) → Observation
  ├─ Round 2: THOUGHT → function_call("prometheus_query", {query:"..."}) → Observation
  ├─ Round 3: THOUGHT → DECISION: RESOLVED → A-H 报告
  └─ 全程 SSE 流式推送前端
```

#### MCP Tools（Function Calling）

| Tool | 参数 | 说明 |
|------|------|------|
| `kubectl_execute` | `command: string` | 执行只读 kubectl 命令（get / describe / logs / top / events） |
| `prometheus_query` | `query: string`, `time_range?: string`, `step?: string` | 执行 PromQL 指标查询 |
| `loki_query` | `query: string`, `limit?: int`, `time_range?: string` | 执行 LogQL 日志查询 |

所有工具均为**只读**。写操作（restart / delete / scale / edit）由 LLM 通过 `DECISION: ESCALATE` 升级到人工审批。

新增数据源只需 4 步：
1. 在 `app/core/tools.py` 定义 tool schema（OpenAI function calling 格式）
2. 实现 async executor 函数
3. 注册到 `_TOOL_EXECUTORS` 字典
4. 添加到 `_ALL_TOOLS` 列表

---

## 本地实验环境搭建（kind + Ingress Nginx + Prometheus + Loki）

以下步骤在 **Windows** 上搭建完整可实验的 Kubernetes 单机环境，使 Agent 能真正执行诊断命令。

### 前置条件

| 工具 | 安装方式 | 验证 |
|------|---------|------|
| Docker Desktop | https://docs.docker.com/desktop/setup/install/windows-install/ | `docker version` |
| kubectl | `choco install kubernetes-cli` 或 https://kubernetes.io/docs/tasks/tools/ | `kubectl version --client` |
| helm | `choco install kubernetes-helm` 或 https://helm.sh/docs/intro/install/ | `helm version` |
| kind | `choco install kind` 或 `go install sigs.k8s.io/kind@latest` | `kind version` |

> 若未安装 Chocolatey，可直接从各项目 GitHub Releases 下载二进制放入 PATH。

### Step 1: 创建 kind 集群

```bash
# 创建单节点集群（约 30 秒）
kind create cluster --name sre-lab

# 验证
kubectl cluster-info
kubectl get nodes
```

### Step 2: 安装 Ingress Nginx

```bash
kubectl apply -f https://raw.githubusercontent.com/kubernetes/ingress-nginx/main/deploy/static/provider/kind/deploy.yaml

kubectl wait --namespace ingress-nginx --for=condition=ready pod --selector=app.kubernetes.io/component=controller --timeout=90s
```

### Step 3: 安装 Prometheus

```bash
helm repo add prometheus-community https://helm-charts.itboon.top/prometheus-community --force-update
helm repo update

helm install prometheus prometheus-community/prometheus --namespace monitoring --create-namespace --set server.persistentVolume.enabled=false --set alertmanager.persistentVolume.enabled=false

kubectl wait --namespace monitoring --for=condition=ready pod --selector=app.kubernetes.io/name=prometheus --timeout=120s
```

### Step 4: 安装 Loki

```bash
helm repo add grafana "https://helm-charts.itboon.top/grafana" --force-update
helm repo update

helm install loki grafana/loki-stack --namespace loki --create-namespace --set grafana.enabled=false --set promtail.enabled=true

kubectl wait --namespace loki --for=condition=ready pod/loki-0 --timeout=180s
```

### Step 5: 启动 port-forward

在三个独立的终端窗口中分别运行：

```bash
# 终端 1: Prometheus → localhost:9090
kubectl port-forward -n monitoring svc/prometheus-server 9090:80

# 终端 2: Loki → localhost:3100
kubectl port-forward -n loki svc/loki 3100:3100

# 终端 3: 保持 kind 集群可用
```

### Step 6: 配置 SRE Agent

```bash
# Windows (PowerShell)
$env:EXECUTION_ENABLED = "true"
$env:PROMETHEUS_BASE_URL = "http://localhost:9090"
$env:LOKI_BASE_URL = "http://localhost:3100"

# 验证
curl.exe -s "http://localhost:8080/v1/healthz" | python -m json.tool
```

---

## 模拟故障实验

### A-H 一次性诊断

```bash
kubectl create namespace sre-demo
kubectl -n sre-demo run crash-test --image=busybox --restart=Always -- /bin/sh -c "echo 'starting...' && sleep 3 && exit 1"
```

1. 打开 http://localhost:8080
2. 确认执行模式为"模板匹配"
3. Chat 面板输入告警信息 → 点击发送
4. 查看 A-H 诊断报告和步骤
5. 切换到 Steps 面板 → 勾选步骤 → 点击批准
6. 验证 SQLite 中 steps 表有实际执行结果

### ReAct 自主诊断

```bash
# 前提：已配置 LLM Provider（DeepSeek / OpenAI）
```

1. Settings → 执行模式 → 选择 "LLM 推理"
2. Settings → 启用 ReAct 模式
3. ReAct Trace 面板出现
4. Chat 面板输入告警 → 点击发送
5. 实时观察 Think → Act → Observe SSE 流
6. Agent 自主调用 kubectl / PromQL / LogQL 工具
7. 最终自动产出 A-H 诊断报告或升级到人工

清理：

```bash
kubectl delete namespace sre-demo
```

---

## 配置项参考

| 环境变量 | 默认值 | 说明 |
|---------|--------|------|
| `EXECUTION_ENABLED` | `false` | 是否开启真实执行 |
| `KUBECONFIG` | （空=默认 `~/.kube/config`） | kubeconfig 文件路径 |
| `PROMETHEUS_BASE_URL` | （空） | Prometheus HTTP API 地址 |
| `LOKI_BASE_URL` | （空） | Loki HTTP API 地址 |
| `COMMAND_TIMEOUT_SEC` | `30` | kubectl / HTTP 超时秒数 |
| `OUTPUT_MAX_BYTES` | `32768` | stdout/stderr 截断上限（32KB） |
| `AGENT_DB` | `sqlite+aiosqlite:///agent.db` | SQLite 数据库路径 |

---

## API 端点

| Method | Path | 说明 |
|--------|------|------|
| `POST` | `/v1/chat` | A-H 一次性诊断 |
| `POST` | `/v1/chat/react` | **ReAct 自主诊断（SSE 流）** |
| `POST` | `/v1/command` | 处理 `/approve` `/reject` `/abort` `/pause` `/resume` `/policy` |
| `POST` | `/v1/tool_result` | 接收工具执行输出，驱动下一轮诊断 |
| `GET` | `/v1/sessions` | 列出所有 session |
| `GET` | `/v1/sessions/{id}` | 获取 session 完整历史 |
| `GET` | `/v1/react/traces/{session_id}` | **获取 ReAct 诊断链路追踪** |
| `POST` | `/v1/llm/config` | 设置 session LLM 配置 |
| `GET` | `/v1/llm/config?session_id=` | 查询 LLM 配置（不返回 API Key） |
| `GET` | `/v1/healthz` | 检测 kubectl/Prometheus/Loki 可用性 |
| `GET` | `/health` | 基础健康检查 |
| `GET` | `/` | Web UI |

### ReAct SSE 事件流

```
loop_start → iteration_start → phase(think) → thought
  → phase(act) → action → step_start
  → phase(observe) → step_result → observation → post_check
  → iteration_end
  → ... (循环)
  → phase(resolved) → resolved → loop_end
  或 escalation → loop_end
```

---

## LLM 提供方

| Provider | 默认模型 | Function Calling | 说明 |
|----------|---------|:---:|------|
| `local` | — | ✗ | 本地规则引擎，无需 Key |
| `deepseek` | `deepseek-chat` | ✓ | DeepSeek Chat API（OpenAI 兼容） |
| `openai` | `gpt-4o-mini` | ✓ | OpenAI Chat Completions API |

> Function Calling 是 ReAct 自主诊断模式的核心依赖。Local provider 不支持 function calling，启用 ReAct 时需切换到 DeepSeek 或 OpenAI。

---

## 安全设计

- **Function Calling 约束**：所有 MCP Tool 定义为只读，LLM 无法通过 function_call 执行写操作
- **Shell 注入防护**：kubectl 命令使用 `shlex.split()` + `create_subprocess_exec(*args)`，禁用 `shell=True`
- **写操作保护**：写操作需 LLM 输出 `DECISION: ESCALATE` 走人工审批流程
- **输出截断**：stdout/stderr 最大 32KB
- **超时保护**：子进程和 HTTP 请求均有超时（默认 30s）
- **API Key 安全**：Key 仅存内存，不写入数据库、日志或返回前端
- **双模式隔离**：`EXECUTION_ENABLED=false` 时永不执行任何命令

---

## 故障排查

| 问题 | 检查项 |
|------|--------|
| `kubectl not found in PATH` | `kubectl version --client` |
| `kind cluster unreachable` | `kubectl cluster-info` |
| `Prometheus connection refused` | `netstat -an \| findstr 9090` |
| `Loki connection refused` | `netstat -an \| findstr 3100` |
| ReAct 模式灰色不可选 | Settings → 执行模式 → 选择 "LLM 推理" 并配置 Provider |
| ReAct Trace 面板不显示 | 确认 Settings 中 ReAct 已启用 |
| Function call 失败 | 检查 LLM Provider 是否支持 function calling（DeepSeek/OpenAI 支持） |

---

## 版本历史

| Version | Date | Key Changes |
|---------|------|-------------|
| v0.4.0 | 2026-05-31 | MCP function calling, tool registry, LLMResponse |
| v0.3.0 | 2026-05-30 | Settings 重构, 116→103 tests, Chat 简化 |
| v0.2.0 | 2026-05-29 | ReAct loop, SSE streaming, Trace panel |
| v0.1.0 | 2026-05-27 | Initial: A-H protocol, HITL, policy engine |
