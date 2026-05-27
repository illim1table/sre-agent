import os

DATABASE_URL = os.getenv("AGENT_DB", "sqlite+aiosqlite:///agent.db")

# ── 执行控制 ──
EXECUTION_ENABLED = os.getenv("EXECUTION_ENABLED", "false").lower() == "true"

# ── Kubernetes ──
KUBECONFIG = os.getenv("KUBECONFIG", "")

# ── Prometheus ──
PROMETHEUS_BASE_URL = os.getenv("PROMETHEUS_BASE_URL", "")

# ── Loki ──
LOKI_BASE_URL = os.getenv("LOKI_BASE_URL", "")

# ── 执行参数 ──
COMMAND_TIMEOUT_SEC = int(os.getenv("COMMAND_TIMEOUT_SEC", "30"))
OUTPUT_MAX_BYTES = int(os.getenv("OUTPUT_MAX_BYTES", "32768"))
