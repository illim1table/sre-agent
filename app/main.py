"""SRE Agent HTTP Service —— FastAPI 入口。"""

import asyncio
import json
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.config import EXECUTION_ENABLED, LOKI_BASE_URL, PROMETHEUS_BASE_URL, COMMAND_TIMEOUT_SEC
from app.database import engine
from app.models import Base
from app.api.chat import router as chat_router
from app.api.command import router as command_router
from app.api.tool_result import router as tool_result_router
from app.api.sessions import router as sessions_router
from app.api.llm_config import router as llm_config_router
from app.api.react_chat import router as react_chat_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(
    title="SRE Agent Service",
    description="Kubernetes 集群智能故障处理助手（SRE Agent）后端服务",
    version="0.4.0",
    lifespan=lifespan,
)

# TODO: 生产环境鉴权 —— 在此添加认证中间件
# from fastapi.middleware import Middleware
# from app.auth import AuthMiddleware
# app.add_middleware(AuthMiddleware)

# ── API 路由 ──
app.include_router(chat_router)
app.include_router(command_router)
app.include_router(tool_result_router)
app.include_router(sessions_router)
app.include_router(llm_config_router)
app.include_router(react_chat_router)

# ── 静态文件 (Web UI) ──
_UI_DIR = os.path.join(os.path.dirname(__file__), "ui")

if os.path.isdir(_UI_DIR):
    @app.get("/", response_class=HTMLResponse)
    async def index():
        idx = os.path.join(_UI_DIR, "index.html")
        with open(idx, "r", encoding="utf-8") as f:
            return f.read()

    app.mount("/static", StaticFiles(directory=_UI_DIR), name="ui")


@app.get("/health")
async def health():
    return {"status": "ok", "service": "sre-agent"}


@app.get("/v1/healthz")
async def healthz():
    """健康检查：检测 kubectl / Prometheus / Loki 的可用性。"""
    result = {
        "status": "ok",
        "service": "sre-agent",
        "execution_enabled": EXECUTION_ENABLED,
        "kubectl": {"available": False},
        "prometheus": {"configured": False},
        "loki": {"configured": False},
    }

    # ── kubectl 检测 ──
    if EXECUTION_ENABLED:
        try:
            proc = await asyncio.create_subprocess_exec(
                "kubectl", "version", "--client", "-o", "json",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
            if proc.returncode == 0:
                info = json.loads(stdout.decode("utf-8", errors="replace"))
                result["kubectl"]["available"] = True
                result["kubectl"]["client_version"] = info.get("clientVersion", {}).get("gitVersion", "unknown")
            else:
                result["kubectl"]["available"] = False
                result["kubectl"]["error"] = stderr.decode("utf-8", errors="replace").strip()
        except FileNotFoundError:
            result["kubectl"]["available"] = False
            result["kubectl"]["error"] = "kubectl not found in PATH"
        except asyncio.TimeoutError:
            result["kubectl"]["available"] = False
            result["kubectl"]["error"] = "kubectl version check timed out"
        except Exception as e:
            result["kubectl"]["available"] = False
            result["kubectl"]["error"] = str(e)

        # 集群连通性检测（仅当 client 可用时）
        if result["kubectl"]["available"]:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "kubectl", "get", "nodes", "-o", "json",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
                if proc.returncode == 0:
                    nodes_info = json.loads(stdout.decode("utf-8", errors="replace"))
                    items = nodes_info.get("items", [])
                    result["kubectl"]["nodes"] = len(items)
                    result["kubectl"]["node_names"] = [
                        n.get("metadata", {}).get("name", "?") for n in items
                    ]
                else:
                    result["kubectl"]["cluster_error"] = stderr.decode("utf-8", errors="replace").strip()
            except Exception as e:
                result["kubectl"]["cluster_error"] = str(e)

    # ── Prometheus 检测 ──
    if PROMETHEUS_BASE_URL:
        result["prometheus"]["configured"] = True
        result["prometheus"]["url"] = PROMETHEUS_BASE_URL
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{PROMETHEUS_BASE_URL.rstrip('/')}/api/v1/query", params={"query": "up"})
                if resp.status_code < 500:
                    result["prometheus"]["reachable"] = True
                else:
                    result["prometheus"]["reachable"] = False
                    result["prometheus"]["error"] = f"HTTP {resp.status_code}"
        except Exception as e:
            result["prometheus"]["reachable"] = False
            result["prometheus"]["error"] = str(e)

    # ── Loki 检测 ──
    if LOKI_BASE_URL:
        result["loki"]["configured"] = True
        result["loki"]["url"] = LOKI_BASE_URL
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{LOKI_BASE_URL.rstrip('/')}/ready")
                if resp.status_code < 500:
                    result["loki"]["reachable"] = True
                else:
                    result["loki"]["reachable"] = False
                    result["loki"]["error"] = f"HTTP {resp.status_code}"
        except Exception as e:
            result["loki"]["reachable"] = False
            result["loki"]["error"] = str(e)

    return result
