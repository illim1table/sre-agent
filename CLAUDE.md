# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Install dependencies
pip install -r requirements.txt

# Run the app (default: http://localhost:8080, human-execution mode)
python run.py

# Run with auto-execution enabled (real kubectl/PromQL/LogQL)
$env:EXECUTION_ENABLED = "true"
python run.py

# Run all tests (116 tests, ~0.3s)
python -m pytest tests/ -v

# Run a single test file
python -m pytest tests/test_react_parser.py -v

# Run a single test
python -m pytest tests/test_react_loop.py::test_one_round_resolved -v
```

## Changelog Convention

每次版本迭代后，在 `changelogs/` 目录下创建 `v<major>.<minor>.<patch>.md`，格式参考现有文件。同步更新：
1. `app/ui/index.html` 第 14 行 `<span class="badge">` 版本号
2. `app/main.py` 第 36 行 `version=` 参数
3. 本文件末尾的版本记录

## Architecture

### Dual execution modes (central design decision)

The entire app pivots on `EXECUTION_ENABLED` (env var, default `false`):
- **Human mode** (`false`): `/approve` generates an "execution manifest" — a text list of commands for the user to run manually and paste back via `POST /v1/tool_result`.
- **Auto mode** (`true`): `/approve` spawns real subprocesses (kubectl via `asyncio.create_subprocess_exec` with `shlex.split` args — never `shell=True`) or HTTP calls (Prometheus/Loki via `httpx`), writes results to SQLite `steps.result`.

This mode affects `app/core/executor.py`, `app/api/command.py`, and the ReAct loop in `app/core/react_loop.py` (line 321). The health check at `GET /v1/healthz` reports reachability of kubectl, Prometheus, and Loki.

### Two diagnostic protocols (coexisting)

The app supports two distinct interaction patterns with the LLM:

1. **One-shot A-H protocol** (`POST /v1/chat` → `app/api/chat.py`): LLM produces a complete A-H structured report with `[STEP n]` blocks in one response. Used by the "发送" button in Chat panel. The system prompt is `app/system_prompt.txt` (12-section Chinese prompt defining the A-H format, policy, approval protocol).

2. **ReAct iterative loop** (`POST /v1/chat/react` → `app/api/react_chat.py`): LLM engages in a Think→Act→Observe cycle via SSE streaming. Each iteration the LLM outputs either `THOUGHT + ACTION` (to execute a single tool call) or `DECISION: RESOLVED|ESCALATE` (terminal). The loop runs up to `max_iterations` (default 10), accumulating conversation history. The system prompt is `REACT_SYSTEM_PROMPT` in `app/core/react_prompt.py`. All trace is persisted to the `react_traces` table.

The **local provider** (`app/llm/local.py`) only supports the one-shot protocol — its `generate_react()` immediately returns `DECISION: ESCALATE`. The ReAct protocol requires a remote LLM (DeepSeek/OpenAI).

### Provider registry pattern

`app/llm/registry.py` maintains two in-memory dicts: `_providers[session_id]` and `_api_keys[session_id]`. API keys are never written to DB or logs. Provider instances are cached per session; calling `set_session_config()` evicts the cached instance so the next `get_provider()` rebuilds it. Unknown provider names silently fall back to `LocalRuleBasedProvider`.

### ReAct loop state machine (key internal flow)

`app/core/react_loop.py` — the `react_loop()` async generator yields SSE events through the following states per iteration:

```
loop_start → iteration_start → phase(think) → thought
  → [if DECISION: RESOLVED → resolved → loop_end]
  → [if DECISION: ESCALATE → escalation → loop_end]
  → [if ACTION]:
      → policy.validate_step() → [if blocked: action_blocked → continue loop]
      → approval check: if write or high risk → action_blocked + escalation
      → phase(act) → action → step_start → execute_step()
      → phase(observe) → step_result → observation → post_check
      → append to messages history → iteration_end
  → [if no ACTION and no DECISION]: error event, skip round
```

Key behavioral details:
- Write actions (`type=write`) or `risk=high` actions trigger **immediate escalation** in `auto_approve_read` mode — they don't reach the policy validator (the approval check on line 281 catches them first).
- The policy validator (`Policy.validate_step()`) has a known quirk: it reads `step.get("action", "read")` but the ReAct loop constructs `step_dict` without an `"action"` field, so the validator always sees `action="read"` (the default). This means policy validation on `allowed_actions` currently doesn't apply to ReAct steps.
- LLM call failures in iteration 1 abort the loop; failures in iteration ≥2 trigger escalation.
- The `db_session` parameter in `react_loop()` is unused in the loop body — it's passed through for the API layer's `_persist_react_results()`.

### Parser architecture (two parsers, different formats)

- `app/core/react_parser.py`: Parses the ReAct format (`THOUGHT:`, `ACTION:`, `DECISION:`) using regex. Returns `ReactOutput` dataclass with `ReactThought`, `ReactAction`, `ReactDecision`. DECISION takes priority over ACTION — if both appear, ACTION is ignored.
- `app/core/sections.py`: Parses the one-shot A-H format (`A. ` through `H. `) and extracts `[STEP n]` blocks from section H. Also handles placeholder substitution (`<your-namespace>` → actual namespace).

### Frontend Settings architecture

The Settings panel (`app/ui/index.html` line 179) uses a 4-card grid layout:
1. **Execution Mode**: Radio toggle (template/LLM) — switching to template disables the LLM card via CSS `section-disabled` class
2. **LLM Provider**: Existing provider configuration, reused from the old "LLM Settings" tab
3. **ReAct Configuration**: Settings stored in `localStorage` (`sre-agent-react-settings` key), not in the backend. When ReAct is disabled, the Chat panel "Auto" button is greyed out.
4. **Safety Policy**: Visual tag-based UI that serializes to `/policy set` commands sent to `POST /v1/command`. Uses click-to-toggle tag chips.

### Database schema

SQLite via SQLAlchemy async + aiosqlite. Five tables:
- `sessions`: status (`active|paused|aborted`), `alert_context` (JSON), `llm_config` (JSON, no api_key)
- `policies`: per-session policy constraints (1:1 with sessions)
- `messages`: chat history with parsed A-H `sections` (JSON)
- `steps`: parsed `[STEP n]` blocks with execution `result` (JSON)
- `react_traces`: per-iteration records of the ReAct loop (thought, action fields, exit_code, decision)

### Environment variables (all in `app/config.py`)

`EXECUTION_ENABLED`, `KUBECONFIG`, `PROMETHEUS_BASE_URL`, `LOKI_BASE_URL`, `COMMAND_TIMEOUT_SEC` (default 30), `OUTPUT_MAX_BYTES` (default 32768), `AGENT_DB` (default `sqlite+aiosqlite:///agent.db`).

### Key file relationships (non-obvious)

- `app/system_prompt.txt` is loaded by `app/api/chat.py` AND `app/api/react_chat.py` (line 25-27) at module import time — changing it requires a server restart.
- `app/core/observation.py` (`build_observation`) produces the human-readable observation text shown in SSE events, while `app/core/react_prompt.py` (`build_react_observation`) produces the observation text injected into the LLM conversation history. They serve different consumers.
- The `Policy` dataclass in `app/core/policy.py` is separate from the `Policy` ORM model in `app/models.py` — the former is the runtime engine, the latter is DB persistence. `Policy.from_dict()` bridges them.
- `app/core/executor.py` provides both the low-level executors (`KubectlExecutor`, `PrometheusExecutor`, `LokiExecutor`) AND the orchestration helpers (`validate_and_build_plan`, `generate_start_event`, `generate_result_event`, `generate_post_check`, `build_execution_manifest`) used by both the one-shot `/approve` flow and the ReAct loop.

## Version History

| Version | Date | Key Changes |
|---------|------|-------------|
| v0.3.0 | 2026-05-30 | Settings 重构, 116 tests, Chat 简化, CLAUDE.md |
| v0.2.0 | 2026-05-29 | ReAct loop, SSE streaming, Trace panel |
| v0.1.0 | 2026-05-27 | Initial: A-H protocol, HITL, policy engine |

See `changelogs/` for full details per version.
