# SRE Agent - Kubernetes 集群智能故障处理助手

基于 FastAPI 的 Agent HTTP 服务 + Web UI，实现 SYSTEM_PROMPT.txt 定义的 SRE 诊断与审批协议。

**Windows 优先** — 所有命令、脚本和文档均针对 Windows PowerShell 设计，同时兼容 Git Bash / WSL / Linux / macOS。

支持双模式运行：

- **人工执行模式**（`EXECUTION_ENABLED=false`，默认）：`/approve` 后生成待人工执行清单
- **自动执行模式**（`EXECUTION_ENABLED=true`）：`/approve` 后真实执行 kubectl / PromQL / LogQL，结果写入 SQLite

## 目录结构

```
├── system_prompt.txt          # 系统提示词（行为规范来源）
├── run.py                     # 启动入口（跨平台）
├── run.ps1                    # Windows PowerShell 启动脚本
├── requirements.txt
├── README.md
└── app/
    ├── main.py                # FastAPI 入口 + /v1/healthz + 静态文件托管
    ├── config.py              # 配置（含 EXECUTION_ENABLED 等 7 项）
    ├── database.py            # SQLAlchemy async + aiosqlite
    ├── models.py              # ORM: Session / Policy / Message / Step
    ├── schemas.py             # Pydantic 请求/响应模型
    ├── llm/
    │   ├── base.py            # LLMProvider 抽象接口
    │   ├── local.py           # 本地规则引擎（5 种告警模板）
    │   ├── deepseek.py        # DeepSeek Provider（OpenAI 兼容）
    │   ├── openai.py          # OpenAI GPT Provider
    │   ├── _openai_compatible.py  # OpenAI-compatible HTTP 客户端基类
    │   └── registry.py        # Provider 注册中心 + API Key 内存管理
    ├── core/
    │   ├── policy.py          # 策略引擎
    │   ├── parser.py          # 命令解析器
    │   ├── executor.py        # 步骤执行器（含 Kubectl/Prometheus/Loki 真实执行器）
    │   └── sections.py        # A-H 段解析 + [STEP n] 提取
    ├── api/
    │   ├── chat.py            # POST /v1/chat
    │   ├── command.py         # POST /v1/command（/approve 集成真实执行）
    │   ├── tool_result.py     # POST /v1/tool_result
    │   ├── sessions.py        # GET /v1/sessions, GET /v1/sessions/{id}
    │   └── llm_config.py      # POST/GET /v1/llm/config
    └── ui/
        ├── index.html         # Web UI 主页面
        ├── style.css          # 样式
        └── app.js             # 前端逻辑
```

## 快速启动

### 方式 1：PowerShell 脚本（推荐）

```powershell
# 安装依赖
pip install -r requirements.txt

# 人工执行模式（默认）
.\run.ps1

# 自动执行模式
.\run.ps1 -AutoExecute

# 指定端口
.\run.ps1 -Port 9090
```

### 方式 2：手动设置环境变量

```powershell
# PowerShell — 人工执行模式（默认）
pip install -r requirements.txt
python run.py

# 自动执行模式
$env:EXECUTION_ENABLED = "true"
python run.py
```

服务运行在 http://localhost:8080

---

## 本地实验环境搭建（kind + Ingress Nginx + Prometheus + Loki）

以下步骤在 **Windows** 上搭建完整可实验的 Kubernetes 单机环境。

### 前置条件

| 工具 | 安装方式 | 验证 |
|------|---------|------|
| Docker Desktop | https://docs.docker.com/desktop/setup/install/windows-install/ | `docker version` |
| kubectl | `winget install Kubernetes.kubectl` 或 `choco install kubernetes-cli` | `kubectl version --client` |
| helm | `winget install Helm.Helm` 或 `choco install kubernetes-helm` | `helm version` |
| kind | `winget install Kubernetes.kind` 或 `choco install kind` | `kind version` |
| Git for Windows | https://git-scm.com/download/win （提供 Git Bash，可选） | `git --version` |

> **winget** 是 Windows 11 内置的包管理器。Windows 10 用户可使用 Chocolatey（`choco`）或手动下载二进制。

### Step 1: 创建 kind 集群

```powershell
# 创建单节点集群（约 30 秒）
kind create cluster --name sre-lab

# 验证
kubectl cluster-info
kubectl get nodes
# 应输出: NAME                 STATUS   ROLES           AGE   VERSION
#          kind-control-plane   Ready    control-plane   1m    v1.x.x
```

### Step 2: 安装 Ingress Nginx

```powershell
# 使用 kind 专用部署（暴露 80/443 到宿主机）
kubectl apply -f https://raw.githubusercontent.com/kubernetes/ingress-nginx/main/deploy/static/provider/kind/deploy.yaml

# 等待就绪（约 1 分钟）
kubectl wait --namespace ingress-nginx `
  --for=condition=ready pod `
  --selector=app.kubernetes.io/component=controller `
  --timeout=90s

# 验证
kubectl -n ingress-nginx get pods
```

### Step 3: 安装 Prometheus

```powershell
# 添加 Helm repo
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update

# 安装（最小化配置，适合实验）
helm install prometheus prometheus-community/prometheus `
  --namespace monitoring --create-namespace `
  --set server.persistentVolume.enabled=false `
  --set alertmanager.persistentVolume.enabled=false

# 等待就绪
kubectl wait --namespace monitoring `
  --for=condition=ready pod `
  --selector=app.kubernetes.io/name=prometheus `
  --timeout=120s
```

### Step 4: 安装 Loki

```powershell
# 添加 Grafana Helm repo
helm repo add grafana https://grafana.github.io/helm-charts
helm repo update

# 安装 Loki（最小化，不含 Grafana）
helm install loki grafana/loki-stack `
  --namespace loki --create-namespace `
  --set grafana.enabled=false `
  --set promtail.enabled=true

# 等待就绪
kubectl wait --namespace loki `
  --for=condition=ready pod `
  --selector=app.kubernetes.io/name=loki `
  --timeout=120s
```

### Step 5: 启动 port-forward（暴露到 localhost）

在三个独立的 PowerShell 终端窗口中分别运行：

```powershell
# 终端 1: Prometheus → localhost:9090
kubectl port-forward -n monitoring svc/prometheus-server 9090:80

# 终端 2: Loki → localhost:3100
kubectl port-forward -n loki svc/loki 3100:3100

# 终端 3: 保持 kind 集群可用（无需操作）
```

验证：

```powershell
# Prometheus（PowerShell 中请使用 curl.exe）
curl.exe -s "http://localhost:9090/api/v1/query?query=up" | python -m json.tool

# Loki
curl.exe -s "http://localhost:3100/ready"
# 应返回: Ready
```

> **注意**：PowerShell 内置的 `curl` 是 `Invoke-WebRequest` 的别名，参数不兼容。请使用 `curl.exe`（Windows 10 1803+ 自带）或 Git Bash 中的 `curl`。

### Step 6: 配置 SRE Agent 环境变量

```powershell
# PowerShell — 在运行 .\run.ps1 的终端中设置
$env:EXECUTION_ENABLED = "true"
$env:PROMETHEUS_BASE_URL = "http://localhost:9090"
$env:LOKI_BASE_URL = "http://localhost:3100"
# KUBECONFIG 默认为 ~/.kube/config，通常无需修改

# 启动服务
.\run.ps1 -AutoExecute
```

验证配置：

```powershell
curl.exe -s "http://localhost:8080/v1/healthz" | python -m json.tool
```

预期输出中 `execution_enabled: true`，`kubectl.available: true`，`prometheus.reachable: true`，`loki.reachable: true`。

---

## 模拟故障实验

部署一个会 CrashLoopBackOff 的 Pod 来验证 Agent 诊断链路。

```powershell
# 创建测试 namespace 和会崩溃的 Pod
kubectl create namespace sre-demo

kubectl -n sre-demo run crash-test `
  --image=busybox `
  --restart=Always `
  -- /bin/sh -c "echo 'starting...' && sleep 3 && exit 1"

# 等待 CrashLoopBackOff
kubectl -n sre-demo get pods -w
# 约 30 秒后状态变为 CrashLoopBackOff
```

完整实验链路：

1. 打开 http://localhost:8080
2. 在 Chat 面板输入：`sre-demo namespace 出现 CrashLoopBackOff，pod crash-test 反复重启`
3. 点击发送，确认出现 A-H 诊断报告和 [STEP n] 步骤
4. 切换到 Steps 面板，勾选所有步骤
5. 点击 `/approve 批准选中`
6. **验证**：服务端真实执行 kubectl 命令，返回 JSONL 事件含真实 exit_code
7. 确认 agent.db 中 steps 表的 result 字段有实际执行输出
8. （可选）通过 `/v1/tool_result` 手工补充额外信息

清理实验资源：

```powershell
kubectl delete namespace sre-demo
```

---

## 配置项参考

| 环境变量 | 默认值 | 说明 |
|---------|--------|------|
| `EXECUTION_ENABLED` | `false` | 是否开启真实执行。设为 `true` 后 /approve 将真实执行 kubectl/PromQL/LogQL |
| `KUBECONFIG` | （空=默认 `~/.kube/config`） | kubeconfig 文件路径 |
| `PROMETHEUS_BASE_URL` | （空） | Prometheus HTTP API 地址，如 `http://localhost:9090` |
| `LOKI_BASE_URL` | （空） | Loki HTTP API 地址，如 `http://localhost:3100` |
| `COMMAND_TIMEOUT_SEC` | `30` | kubectl 子进程 / HTTP 请求超时秒数 |
| `OUTPUT_MAX_BYTES` | `32768` | stdout/stderr 截断上限（32KB），超出保留头尾 |
| `AGENT_DB` | `sqlite+aiosqlite:///agent.db` | SQLite 数据库路径 |

### PowerShell 环境变量设置

```powershell
# 临时设置（当前终端会话）
$env:EXECUTION_ENABLED = "true"
$env:PROMETHEUS_BASE_URL = "http://localhost:9090"

# 永久设置（用户级别）
[Environment]::SetEnvironmentVariable("EXECUTION_ENABLED", "true", "User")

# 永久设置（系统级别，需管理员权限）
[Environment]::SetEnvironmentVariable("EXECUTION_ENABLED", "true", "Machine")
```

---

## API 端点

| Method | Path | 说明 |
|--------|------|------|
| `POST` | `/v1/chat` | 输入告警/上下文，LLM 产出 A-H + 解析 [STEP n] |
| `POST` | `/v1/command` | 处理 `/approve` `/reject` `/abort` `/pause` `/resume` `/policy` |
| `POST` | `/v1/tool_result` | 接收 kubectl/PromQL/LogQL 执行输出，驱动下一轮诊断 |
| `GET` | `/v1/sessions` | 列出所有 session |
| `GET` | `/v1/sessions/{id}` | 获取 session 完整历史 |
| `POST` | `/v1/llm/config` | 为 session 设置 LLM 提供方配置 |
| `GET` | `/v1/llm/config?session_id=` | 查询 session 的 LLM 配置（不返回 API Key） |
| `GET` | `/v1/healthz` | 检测 kubectl/Prometheus/Loki 可用性 |
| `GET` | `/health` | 基础健康检查 |
| `GET` | `/` | Web UI |

### /v1/healthz 响应示例

```json
{
  "status": "ok",
  "service": "sre-agent",
  "execution_enabled": true,
  "kubectl": {
    "available": true,
    "client_version": "v1.30.0",
    "nodes": 1,
    "node_names": ["kind-control-plane"]
  },
  "prometheus": {
    "configured": true,
    "reachable": true,
    "url": "http://localhost:9090"
  },
  "loki": {
    "configured": true,
    "reachable": true,
    "url": "http://localhost:3100"
  }
}
```

---

## 验收用例

以下用例均使用 PowerShell 语法。注意：**必须使用 `curl.exe` 而非 `curl`**（后者是 `Invoke-WebRequest` 的别名）。

### 用例 1: 自动执行 kubectl steps（EXECUTION_ENABLED=true）

```powershell
# 前提：已搭建 kind 集群且 EXECUTION_ENABLED=true
# 1. 发送告警
curl.exe -s -X POST http://localhost:8080/v1/chat `
  -H "Content-Type: application/json" `
  -d '{"message":"pod crash test crashloopbackoff","context":{"namespace":"sre-demo"}}' | python -m json.tool

# 记下 session_id 和 steps

# 2. 审批所有步骤
curl.exe -s -X POST http://localhost:8080/v1/command `
  -H "Content-Type: application/json" `
  -d '{"session_id":"<SESSION_ID>","command":"/approve steps=all"}' | python -m json.tool

# 3. 验证：events 中应包含真实 exit_code=0 的 step_result 事件
# 确认 stdout_snippet 中有实际 kubectl 输出（如 pod 列表、事件等）
```

### 用例 2: 写操作被 policy 拒绝

```powershell
curl.exe -s -X POST http://localhost:8080/v1/command `
  -H "Content-Type: application/json" `
  -d '{"session_id":"<SESSION_ID>","command":"/approve steps=all"}' | python -m json.tool

# 验证：blocked steps 的 status 为 "blocked"，含 block_reason
```

### 用例 3: Prometheus/Loki 未配置时不崩溃

```powershell
$env:PROMETHEUS_BASE_URL = ""
$env:LOKI_BASE_URL = ""

# 审批包含 promql/logql steps
# 验证：返回明确错误 "PROMETHEUS_BASE_URL not configured"
# 服务不应崩溃，其他 kubectl steps 正常执行
```

### 用例 4: /v1/healthz 检测准确性

```powershell
# 全部配置正确时
curl.exe -s "http://localhost:8080/v1/healthz" | python -m json.tool
# 预期：kubectl.available=true, prometheus.reachable=true, loki.reachable=true

# 停止 Prometheus port-forward 后
curl.exe -s "http://localhost:8080/v1/healthz" | python -m json.tool
# 预期：prometheus.reachable=false, prometheus.error 含 "connection refused"
```

---

## 手动执行命令参考

当 `EXECUTION_ENABLED=false` 时，`/approve` 会生成待人工执行清单。以下为常用命令在 PowerShell 和 Git Bash 中的对照：

| 操作 | PowerShell | Git Bash / Linux |
|------|-----------|------------------|
| 列出 Pod | `kubectl -n <ns> get pods` | 相同 |
| 查看事件（最近 80 条） | `kubectl -n <ns> get events --sort-by=.lastTimestamp \| Select-Object -Last 80` | `kubectl -n <ns> get events --sort-by=.lastTimestamp \| tail -n 80` |
| 查看日志 | `kubectl -n <ns> logs <pod> --tail=200` | 相同 |
| 查看 Pod 详情 | `kubectl -n <ns> describe pod <pod>` | 相同 |
| 回滚历史 | `kubectl -n <ns> rollout history deploy/<name>` | 相同 |
| API 调用 | `curl.exe -s <url>` | `curl -s <url>` |
| 设置环境变量 | `$env:VAR = "value"` | `export VAR=value` |
| 删除文件 | `Remove-Item agent.db` | `rm -f agent.db` |
| 查找端口占用 | `netstat -ano \| findstr 8080` | `netstat -an \| grep 8080` |
| 停止进程 | `Stop-Process -Name python` | `pkill -f uvicorn` |

---

## 安全设计

- **Shell 注入防护**：kubectl 命令使用 `shlex.split(cmd, posix=True)` 解析为参数数组，以 `asyncio.create_subprocess_exec(*args)` 执行，绝不使用 `shell=True`
- **写操作保护**：默认 `allowed_actions=["read"]`，缺 rollback 的写操作一律拒绝
- **输出截断**：stdout/stderr 最大 32KB，保留头尾各半
- **超时保护**：子进程和 HTTP 请求均有超时（默认 30s）
- **API Key 安全**：Key 仅存内存，不写入数据库、日志或返回前端
- **双模式隔离**：`EXECUTION_ENABLED=false`（默认）时永远不会执行任何命令

---

## 故障排查

| 问题 | 检查项 |
|------|--------|
| `kubectl not found in PATH` | `kubectl version --client` 确认已安装；检查 PATH 环境变量 |
| `kind cluster unreachable` | `kubectl cluster-info` 确认 kubeconfig 指向正确集群 |
| `Prometheus connection refused` | 确认 port-forward 正在运行：`netstat -ano \| findstr 9090` |
| `Loki connection refused` | 确认 port-forward 正在运行：`netstat -ano \| findstr 3100` |
| `ingress-nginx pods not found` | `kubectl -n ingress-nginx get pods` 确认已部署 |
| `helm install 超时` | 检查 Docker Desktop 是否运行：`docker ps` |
| `kind create 失败` | 检查 Docker Desktop 资源充足（建议 4GB+ RAM）；如使用 WSL2，确认 Docker 集成已启用 |
| `subprocess 编码乱码` | 系统默认 UTF-8；如命令输出非 UTF-8，executor 使用 `errors=replace` |
| `curl: (1) SSL error` | PowerShell 中请使用 `curl.exe` 而非 `curl`（后者是 Invoke-WebRequest） |
| `端口 8080 被占用` | `netstat -ano \| findstr 8080` 查找占用进程，`Stop-Process -Id <PID>` 终止 |
| Python 未找到 | 确保 Python 在 PATH 中，推荐使用 `python` 启动器或 venv |

---

## LLM 提供方

SRE Agent 支持三种 LLM 后端（独立于执行模式）：

| Provider | 默认模型 | 说明 |
|----------|---------|------|
| `local` | — | 本地规则引擎，无需 Key，无网络依赖 |
| `deepseek` | `deepseek-chat` | DeepSeek Chat API |
| `openai` | `gpt-4o-mini` | OpenAI Chat Completions API |

通过 UI（http://localhost:8080 → LLM Settings）或 API 配置，失败自动回退到 local。
