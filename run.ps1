# SRE Agent — Windows PowerShell 启动脚本
# 用法: .\run.ps1                     （默认人工执行模式）
#       .\run.ps1 -AutoExecute        （自动执行模式）
#       .\run.ps1 -Port 9090          （指定端口）

param(
    [switch]$AutoExecute,
    [int]$Port = 8080
)

$ErrorActionPreference = "Stop"

# ── 环境变量 ──
if ($AutoExecute) {
    $env:EXECUTION_ENABLED = "true"
    Write-Host "[INFO] EXECUTION_ENABLED = true (自动执行模式)" -ForegroundColor Yellow
} else {
    $env:EXECUTION_ENABLED = "false"
    Write-Host "[INFO] EXECUTION_ENABLED = false (人工执行模式)" -ForegroundColor Cyan
}

# 以下按需取消注释并修改：
# $env:PROMETHEUS_BASE_URL = "http://localhost:9090"
# $env:LOKI_BASE_URL = "http://localhost:3100"
# $env:KUBECONFIG = "$env:USERPROFILE\.kube\config"
# $env:COMMAND_TIMEOUT_SEC = "30"
# $env:OUTPUT_MAX_BYTES = "32768"
# $env:AGENT_DB = "sqlite+aiosqlite:///agent.db"

Write-Host "[INFO] 启动 SRE Agent 于 http://localhost:$Port" -ForegroundColor Green
Write-Host "[INFO] 按 Ctrl+C 停止服务" -ForegroundColor Green

python -m uvicorn app.main:app --host 127.0.0.1 --port $Port
