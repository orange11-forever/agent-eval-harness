# Multi-Target Registry & Generic Adapters Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enable evaluating multiple real business agents and OpenAI-compatible LLMs alongside built-in demos through a single operator-managed JSON target registry (`python`, `http`, `openai_chat`) shared across the FastAPI API, React workbench, and pytest CI gate.

**Architecture:** Replace the single-env-var `backend/app/core/adapters.py` module with a focused `backend/app/core/adapters/` package (`python_adapter.py`, `http_adapter.py`, `openai_adapter.py`, `registry.py`) that resolves target IDs into standard `AgentFactory` (`Callable[[], AgentSession]`) callables without modifying `UserSimulator`, `AttemptTrace`, or database schemas. Expose sanitized target metadata via `GET /api/targets`, resolve targets on demand in `POST /api/runs` and `plugins/pytest_harness.py`, and render dynamic target cards in `frontend/src/ui.tsx`.

**Tech Stack:** Python 3.11+, FastAPI, Pydantic v2 (`extra="forbid"`), httpx (`AsyncClient` / `MockTransport`), pytest, React 18, TypeScript 5.9, Vite 7.

**Spec:** [2026-12-08-multi-target-adapters-design.md](file:///E:/agent-eval-harness/docs/superpowers/specs/2026-12-08-multi-target-adapters-design.md)

## Global Constraints

- Zero new Python or npm dependencies; reuse stdlib (`json`, `importlib`, `os`), `pydantic`, `httpx`, React 18, and Lucide.
- Zero database schema migrations (`RunRow.options` stores JSON; `RunSummary.agent` is already `str`).
- Strict backward compatibility: `demo`, `demo-regression`, `HARNESS_AGENT_FACTORY` (`custom`), `from backend.app.core.adapters import configured_factory`, all existing `/api/*` endpoints, and all existing pytest flags must continue working unchanged.
- Operator trust boundary: `POST /api/runs` never accepts raw URLs, Python import paths, or secrets; `GET /api/targets` never leaks resolved env secrets, URLs, or module paths.
- All new tests must run 100% offline using `httpx.MockTransport` and `tmp_path`; on Windows PowerShell, pass `--basetemp=artifacts/pytest-tmp` when running pytest if `WinError 5` occurs on system temp.

## Review Focus

1. **Secret leakage in responses, errors, and `/api/targets`** — If an HTTP service or OpenAI provider echoes an `Authorization` token or API key in a response or error, `AttemptTrace` must redact it, and `GET /api/targets` must omit URLs, module paths, and secret values. *(Pinned in Tasks 2, 3, 5)*
2. **Oversized (>512 KiB) or non-JSON HTTP responses** — An HTTP agent returning HTML 502 or an oversized JSON body must fail safely (`TransientAgentError` on 502, non-retryable `ValueError` on invalid/oversized payload) without exposing raw HTML/headers. *(Pinned in Task 2)*
3. **Malformed LLM tool-call JSON arguments or unknown tool names** — When an `openai_chat` model emits invalid JSON arguments or calls an unregistered tool, record a failed `tool` step via `record_tool(..., error=...)` and return a `role: "tool"` error message so the model can recover instead of crashing. *(Pinned in Task 3)*
4. **Hot-reload & strict config failure handling** — Editing `targets.json` must take effect on the next `GET /api/targets` or `POST /api/runs` without restart; an explicit `HARNESS_TARGETS_FILE` pointing to a missing/malformed file or shadowing reserved IDs (`demo`, `demo-regression`) must fail loudly (`503` / `TargetConfigError`), never silently fall back. *(Pinned in Tasks 4, 5)*
5. **Unconfigured target selection in API and UI** — Targets missing a required env var (or `custom` without `HARNESS_AGENT_FACTORY`) must report `configured=False` with a safe `status_hint` in `GET /api/targets`, return `422` on `POST /api/runs`, and disable submission in `NewRunDrawer`. *(Pinned in Tasks 5, 6)*

---

## File Structure

- Modify: `backend/app/models/trace.py` — relax `RunOptions.agent` pattern; add `TargetKind`, `TargetSummary`.
- Modify: `backend/app/core/runner.py` — require explicit `agent_factory` for any `options.agent` other than `"demo"` / `"demo-regression"`.
- Replace `backend/app/core/adapters.py` with package `backend/app/core/adapters/`:
  - Create: `backend/app/core/adapters/__init__.py` — re-export public adapter & registry symbols (including `configured_factory`).
  - Create: `backend/app/core/adapters/python_adapter.py` — `load_factory`, `configured_factory`.
  - Create: `backend/app/core/adapters/http_adapter.py` — `HttpTargetConfig`, `HttpAgentSession`, `build_http_factory`.
  - Create: `backend/app/core/adapters/openai_adapter.py` — `ToolSpec`, `OpenAIChatTargetConfig`, `OpenAIChatSession`, `support_demo_tools`, `build_openai_factory`.
  - Create: `backend/app/core/adapters/registry.py` — `PythonTargetConfig`, `TargetsFile`, `TargetConfigError`, `TargetNotFoundError`, `TargetRegistry`, `load_registry`.
- Modify: `backend/app/main.py` — add `targets_path` to `create_app`/`Jobs`, `GET /api/targets`, registry resolution in `POST /api/runs`.
- Modify: `plugins/pytest_harness.py` — allow arbitrary target IDs in `--eval-agent`, add `--eval-targets`, resolve via `load_registry`.
- Modify: `frontend/src/api.ts`, `frontend/src/ui.tsx`, `frontend/src/styles.css` — dynamic `/targets` loading, kind badges, unconfigured state handling.
- Create: `targets.example.json`; Modify: `docker-compose.yml`, `README.md`.
- Tests: `tests/test_adapters.py`, `tests/test_http_adapter.py`, `tests/test_openai_adapter.py`, `tests/test_target_registry.py`, `tests/test_targets_api.py`, `tests/test_pytest_gate.py`.

---

### Task 1: Shared Contracts, Runner Guard & Python Adapter Package

**Files:**
- Modify: `backend/app/models/trace.py:16-113`
- Modify: `backend/app/core/runner.py:41-56`
- Delete: `backend/app/core/adapters.py`
- Create: `backend/app/core/adapters/__init__.py`
- Create: `backend/app/core/adapters/python_adapter.py`
- Test: `tests/test_adapters.py`

**Interfaces:**
- Consumes: `Contract` from `backend.app.models.trace`; `AgentSession` from `backend.app.core.simulator`.
- Produces:
  - `backend.app.models.trace`: `TARGET_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"`, `TargetKind = Literal["builtin", "python", "http", "openai_chat"]`, `TargetSummary(Contract)` with fields `(id: str, kind: TargetKind, title: str, description: str = "", model: str | None = None, configured: bool = True, status_hint: str = "")`, `RunOptions.agent: str = Field(default="demo", pattern=TARGET_ID_PATTERN)`.
  - `backend.app.core.adapters.python_adapter`: `load_factory(spec: str, kwargs: dict[str, JsonValue] | None = None) -> Callable[[], AgentSession]`, `configured_factory() -> Callable[[], AgentSession]`.
  - `backend.app.core.adapters.__init__`: re-exports `load_factory`, `configured_factory`.

- [ ] **Step 1: Write failing tests in `tests/test_adapters.py`**

Add tests alongside existing `test_custom_factory_is_chosen_by_operator`:
```python
from pydantic import ValidationError
from backend.app.core.adapters import load_factory
from backend.app.core.runner import Runner
from backend.app.models.trace import RunOptions, TargetSummary


def test_load_factory_passes_kwargs_and_validates_spec():
    factory = load_factory("collections:deque", {"maxlen": 3})
    q = factory()
    assert type(q).__name__ == "deque" and q.maxlen == 3
    with pytest.raises(ValueError, match="module:factory"):
        load_factory("os.system")
    with pytest.raises(ValueError, match="could not be imported"):
        load_factory("nonexistent_pkg_xyz:Factory")


def test_run_options_accepts_target_ids_and_runner_requires_factory():
    opts = RunOptions(agent="support-gpt4o.v1")
    assert opts.agent == "support-gpt4o.v1"
    with pytest.raises(ValidationError):
        RunOptions(agent="../evil")
    with pytest.raises(ValueError, match="agent_factory"):
        Runner(opts)
    summary = TargetSummary(id="support-gpt4o", kind="openai_chat", title="GPT-4o", model="gpt-4o-mini")
    assert summary.configured is True and summary.status_hint == ""
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_adapters.py -v`
Expected: FAIL (`ImportError` on `load_factory` / `TargetSummary`, `ValidationError` on `RunOptions(agent="support-gpt4o.v1")`).

- [ ] **Step 3: Update `backend/app/models/trace.py` and `backend/app/core/runner.py`**

In `backend/app/models/trace.py`:
- Add `TARGET_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"` and `TargetKind = Literal["builtin", "python", "http", "openai_chat"]`.
- Update `RunOptions.agent` to `str = Field(default="demo", pattern=TARGET_ID_PATTERN)`.
- Add `TargetSummary(Contract)` with exact fields listed in Interfaces.

In `backend/app/core/runner.py`:
- In `Runner.__init__`, when `agent_factory is None`: only build `partial(DemoAgent, regression=options.agent == "demo-regression")` if `options.agent in {"demo", "demo-regression"}`; otherwise raise `ValueError(f"Agent '{options.agent}' requires an explicit agent_factory.")`.

- [ ] **Step 4: Replace `backend/app/core/adapters.py` with `backend/app/core/adapters/` package**

- Delete `backend/app/core/adapters.py`.
- Create `backend/app/core/adapters/python_adapter.py`: implement `load_factory(spec: str, kwargs: dict[str, JsonValue] | None = None)` validating `module:attribute` identifiers, importing via `importlib.import_module`, verifying `callable(factory)`, and returning `functools.partial(factory, **kwargs)` when `kwargs` is non-empty (else `factory`). Implement `configured_factory()` delegating to `load_factory(os.getenv("HARNESS_AGENT_FACTORY", ""))` preserving the exact error message `"Set HARNESS_AGENT_FACTORY to module:factory for a custom agent."`.
- Create `backend/app/core/adapters/__init__.py` re-exporting `configured_factory` and `load_factory`.

- [ ] **Step 5: Run tests to verify pass**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_adapters.py tests/test_engine.py -v --basetemp=artifacts/pytest-tmp`
Expected: PASS (all tests in both files pass).

- [ ] **Step 6: Commit**

```powershell
git add backend/app/models/trace.py backend/app/core/runner.py backend/app/core/adapters tests/test_adapters.py
git commit -m "Refactor adapters package and relax agent target contract"
```

---

### Task 2: HTTP Remote Agent Adapter

**Files:**
- Create: `backend/app/core/adapters/http_adapter.py`
- Modify: `backend/app/core/adapters/__init__.py`
- Test: `tests/test_http_adapter.py`

**Interfaces:**
- Consumes: `Contract` from `backend.app.models.trace`; `TransientAgentError` from `backend.app.core.runner`; `current_evaluation_id`, `public_value`, `record_decision`, `record_tool`, `record_usage` from `backend.app.core.tracer`.
- Produces (`backend.app.core.adapters.http_adapter`):
  - `HttpTargetConfig(Contract)`: fields `type: Literal["http"] = "http"`, `title: str | None = None`, `description: str = ""`, `url: str`, `headers: dict[str, str] = Field(default_factory=dict)`, `timeout_s: float | None = Field(default=None, gt=0, le=600)` — validates `url` scheme is `http`/`https`, non-empty `host`, and no `userinfo`; validates any `"env:VAR"` header value has a valid non-empty env var name `^[A-Za-z_][A-Za-z0-9_]*$`.
  - `missing_http_env_vars(config: HttpTargetConfig) -> list[str]` — returns sorted missing env var names referenced via `"env:VAR"`.
  - `HttpAgentSession`: implements `async respond(self, message: str) -> JsonValue`, maintains per-session `session_id` (UUID4) and incrementing `turn` (starting at 1), sends `POST` JSON `{"evaluation_id", "session_id", "turn", "message"}` + `X-Idempotency-Key: <evaluation_id>:<turn>` when `evaluation_id` is present, caps response body at `512 * 1024` bytes, records `decisions`/`tool_calls`/`usage`, masks resolved secret literals via `public_value(..., sensitive_literal=...)`.
  - `build_http_factory(config: HttpTargetConfig, *, transport: httpx.AsyncBaseTransport | None = None) -> Callable[[], HttpAgentSession]` — raises `ValueError` immediately if any referenced `env:VAR` is unset/empty.

- [ ] **Step 1: Write failing tests in `tests/test_http_adapter.py`**

Cover all spec requirements + Review Focus #1 and #2:
```python
import asyncio, json
import httpx, pytest
from pydantic import ValidationError
from backend.app.core.adapters.http_adapter import HttpTargetConfig, build_http_factory
from backend.app.core.runner import Runner, TransientAgentError
from backend.app.models.trace import Expectations, ExpectedTool, GoldenCase, RunOptions


def test_http_config_rejects_bad_url_and_missing_env(monkeypatch):
    with pytest.raises(ValidationError):
        HttpTargetConfig(url="ftp://example.com/eval")
    with pytest.raises(ValidationError):
        HttpTargetConfig(url="https://user:pass@example.com/eval")
    cfg = HttpTargetConfig(url="https://agent.local/turn", headers={"Authorization": "env:MISSING_HTTP_KEY"})
    monkeypatch.delenv("MISSING_HTTP_KEY", raising=False)
    with pytest.raises(ValueError, match="MISSING_HTTP_KEY"):
        build_http_factory(cfg)


def test_http_adapter_multi_turn_trace_and_secret_redaction(monkeypatch):
    monkeypatch.setenv("HTTP_SECRET_TOK", "Bearer super-secret-value-999")
    seen = []
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((body, dict(request.headers)))
        if body["turn"] == 1:
            return httpx.Response(200, json={
                "output": {"action": "clarify", "answer": "Need ID (echo Bearer super-secret-value-999)"},
                "decisions": ["Ask for ticket ID"],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            })
        return httpx.Response(200, json={
            "output": {"action": "lookup", "answer": "INC-100 is open", "ticket_id": "INC-100"},
            "decisions": [{"summary": "Lookup INC-100", "actor": "support"}],
            "tool_calls": [{"name": "get_ticket", "arguments": {"ticket_id": "INC-100"}, "result": {"status": "open"}, "actor": "ticket-desk", "duration_ms": 4.5}],
            "usage": {"input_tokens": 20, "output_tokens": 8, "source": "reported"},
        })
    cfg = HttpTargetConfig(url="https://agent.local/turn", headers={"Authorization": "env:HTTP_SECRET_TOK"})
    factory = build_http_factory(cfg, transport=httpx.MockTransport(handler))
    case = GoldenCase(
        id="http_multi", title="HTTP multi", category="http",
        turns=["Check my ticket", "INC-100"],
        expected=Expectations(answer_pattern="open", tools=[ExpectedTool(name="get_ticket", arguments={"ticket_id": "INC-100"})]),
    )
    result = asyncio.run(Runner(RunOptions(agent="http-test", retries=0), agent_factory=factory).run_case(case))
    assert result.status == "passed"
    assert seen[0][0]["session_id"] == seen[1][0]["session_id"]
    assert seen[0][0]["turn"] == 1 and seen[1][0]["turn"] == 2
    assert seen[0][1]["x-idempotency-key"].endswith(":1")
    assert result.input_tokens == 30 and result.output_tokens == 13
    serialized = json.dumps(result.model_dump(mode="json"))
    assert "super-secret-value-999" not in serialized


def test_http_adapter_timeout_transient_and_oversized_errors():
    def timeout_handler(_):
        raise httpx.ReadTimeout("slow")
    cfg = HttpTargetConfig(url="https://agent.local/turn", timeout_s=5)
    with pytest.raises(TimeoutError):
        asyncio.run(build_http_factory(cfg, transport=httpx.MockTransport(timeout_handler))().respond("hi"))

    for code, exc_cls in [(408, TimeoutError), (504, TimeoutError), (429, TransientAgentError), (502, TransientAgentError), (401, ValueError)]:
        session = build_http_factory(cfg, transport=httpx.MockTransport(lambda _, c=code: httpx.Response(c, text="<html>err</html>")))()
        with pytest.raises(exc_cls):
            asyncio.run(session.respond("hi"))

    huge = build_http_factory(cfg, transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"{" + b"a" * (513 * 1024) + b"}")))()
    with pytest.raises(ValueError, match="Oversized"):
        asyncio.run(huge.respond("hi"))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_http_adapter.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `backend/app/core/adapters/http_adapter.py` and export in `__init__.py`**

Key implementation details:
- Stream response bytes up to `_MAX_RESPONSE_BYTES = 512 * 1024`; raise `ValueError("Oversized HTTP agent response.")` if exceeded.
- Map `httpx.TimeoutException` and HTTP `408`/`504` to `TimeoutError`; map other `httpx.TransportError` and HTTP `429`/`500`/`502`/`503` to `TransientAgentError`; map other non-2xx statuses to `ValueError(f"HTTP agent returned status {status}.")` (never include response body in exception).
- Collect every `"env:VAR"` resolved value (and values for headers matching secret names) into `sensitive_literals`, and apply chained `public_value(val, sensitive_literal=s)` to `output`, `decisions`, and `tool_calls` before recording/returning.
- Response envelope allows extra keys (`extra="ignore"` on internal response parser), requires `"output"` key to be present, parses optional `decisions` (`str | {summary, actor?}`), `tool_calls` (`{name, arguments, result?, error?, actor?, duration_ms?}`), and `usage` (`{input_tokens, output_tokens, source?}`).

- [ ] **Step 4: Run test to verify it passes**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_http_adapter.py -v --basetemp=artifacts/pytest-tmp`
Expected: PASS (all 3 test functions pass).

- [ ] **Step 5: Commit**

```powershell
git add backend/app/core/adapters/http_adapter.py backend/app/core/adapters/__init__.py tests/test_http_adapter.py
git commit -m "Add HTTP remote agent adapter with trace ingestion and redaction"
```

---

### Task 3: OpenAI-Compatible Chat & Tool-Calling Adapter

**Files:**
- Create: `backend/app/core/adapters/openai_adapter.py`
- Modify: `backend/app/core/adapters/__init__.py`
- Test: `tests/test_openai_adapter.py`

**Interfaces:**
- Consumes: `Contract` from `backend.app.models.trace`; `SupportTools` from `backend.app.demo_agent.agent`; `TransientAgentError` from `backend.app.core.runner`; `public_value`, `record_tool`, `record_usage` from `backend.app.core.tracer`; `load_factory` from `backend.app.core.adapters.python_adapter`.
- Produces (`backend.app.core.adapters.openai_adapter`):
  - `ToolSpec` dataclass: `(name: str, description: str, parameters: dict[str, JsonValue], handler: Callable[..., Any], actor: str = "agent")`.
  - `support_demo_tools() -> list[ToolSpec]` — constructs a fresh `SupportTools()` per session and wraps `search_kb`, `get_ticket`, `create_ticket` with JSON schemas (`additionalProperties: false`, required params matching `SupportTools` method signatures).
  - `OpenAIChatTargetConfig(Contract)`: fields `type: Literal["openai_chat"] = "openai_chat"`, `title: str | None = None`, `description: str = ""`, `base_url: str`, `model: str = Field(min_length=1)`, `api_key_env: str | None = None`, `system_prompt: str = ""`, `temperature: float = Field(default=0.0, ge=0, le=2)`, `max_tokens: int = Field(default=1024, ge=1, le=32768)`, `max_tool_rounds: int = Field(default=6, ge=0, le=20)`, `response_format: Literal["text", "json_object"] = "text"`, `toolset: str | None = None`.
  - `missing_openai_env_vars(config: OpenAIChatTargetConfig) -> list[str]`.
  - `OpenAIChatSession`: implements `async respond(self, message: str) -> JsonValue`, maintains multi-turn `messages`, sends `response_format={"type": "json_object"}` on every request when configured, executes up to `max_tool_rounds` tool-calling rounds, runs 1 final tool-free `/chat/completions` call when `max_tool_rounds` is exhausted, strips ```json fences when parsing `json_object`, masks `api_key` and `<think>`/`reasoning_content`, maps timeouts/408/504 to `TimeoutError` and transport/429/5xx to `TransientAgentError`.
  - `build_openai_factory(config: OpenAIChatTargetConfig, *, transport: httpx.AsyncBaseTransport | None = None) -> Callable[[], OpenAIChatSession]`.

- [ ] **Step 1: Write failing tests in `tests/test_openai_adapter.py`**

Cover all spec requirements + Review Focus #1 and #3:
```python
import asyncio, json
import httpx, pytest
from backend.app.core.adapters.openai_adapter import OpenAIChatTargetConfig, build_openai_factory
from backend.app.core.runner import Runner, TransientAgentError
from backend.app.models.trace import Expectations, ExpectedTool, GoldenCase, RunOptions


def test_openai_support_demo_tool_loop_and_json_output(monkeypatch):
    monkeypatch.setenv("TEST_OPENAI_KEY", "sk-live-secret-token-123456")
    requests = []
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(200, json={
                "choices": [{"finish_reason": "tool_calls", "message": {
                    "role": "assistant", "content": None,
                    "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "search_kb", "arguments": '{"topic":"vpn"}'}}],
                }}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 12},
            })
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {
                "role": "assistant",
                "reasoning_content": "private chain of thought",
                "content": '```json\n{"action":"answer","answer":"Use Self Service > Reset VPN (sk-live-secret-token-123456)","ticket_id":null}\n```',
            }}],
            "usage": {"prompt_tokens": 80, "completion_tokens": 25},
        })
    cfg = OpenAIChatTargetConfig(
        base_url="https://api.example.test/v1", model="gpt-4o-mini", api_key_env="TEST_OPENAI_KEY",
        system_prompt="Return JSON.", response_format="json_object", toolset="support_demo",
    )
    factory = build_openai_factory(cfg, transport=httpx.MockTransport(handler))
    case = GoldenCase(
        id="vpn_reset", title="VPN reset", category="kb", turns=["How do I reset VPN?"],
        expected=Expectations(
            answer_pattern="Self Service > Reset VPN",
            output_schema={"type": "object", "required": ["action", "answer", "ticket_id"]},
            tools=[ExpectedTool(name="search_kb", arguments={"topic": "vpn"})],
        ),
    )
    result = asyncio.run(Runner(RunOptions(agent="gpt-test", retries=0), agent_factory=factory).run_case(case))
    assert result.status == "passed"
    assert requests[0]["response_format"] == {"type": "json_object"} and "tools" in requests[0]
    assert result.input_tokens == 130 and result.output_tokens == 37
    dumped = json.dumps(result.model_dump(mode="json"))
    assert "sk-live-secret-token-123456" not in dumped and "private chain of thought" not in dumped


def test_openai_malformed_tool_args_unknown_tool_and_max_rounds_wrapup():
    calls = []
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None,
                "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "search_kb", "arguments": "{bad json"}},
                    {"id": "c2", "type": "function", "function": {"name": "no_such_tool", "arguments": "{}"}},
                ],
            }}]})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": "Recovered final answer",
        }}]})
    cfg = OpenAIChatTargetConfig(
        base_url="http://127.0.0.1:11434/v1", model="qwen2.5", max_tool_rounds=1, toolset="support_demo",
    )
    factory = build_openai_factory(cfg, transport=httpx.MockTransport(handler))
    case = GoldenCase(id="recover", title="Recover", category="tool", turns=["help"], expected=Expectations(answer_pattern="Recovered"))
    result = asyncio.run(Runner(RunOptions(agent="qwen", retries=0), agent_factory=factory).run_case(case))
    assert result.status == "passed"
    assert "tools" in calls[0] and "tools" not in calls[1]
    tool_steps = [s for s in result.steps if s.kind == "tool"]
    assert len(tool_steps) == 2 and all(s.tool.error is not None for s in tool_steps)


def test_openai_error_mapping():
    cfg = OpenAIChatTargetConfig(base_url="https://api.example.test/v1", model="m")
    for exc_or_code, expected in [(httpx.ReadTimeout("t"), TimeoutError), (408, TimeoutError), (504, TimeoutError), (429, TransientAgentError), (503, TransientAgentError)]:
        def h(_, target=exc_or_code):
            if isinstance(target, Exception):
                raise target
            return httpx.Response(target, text="err")
        with pytest.raises(expected):
            asyncio.run(build_openai_factory(cfg, transport=httpx.MockTransport(h))().respond("hi"))


def test_openai_custom_toolset_factory_records_async_tool(monkeypatch):
    # Register a test module/factory returning [ToolSpec(name="ping", ..., handler=async_ping, actor="ops")]
    # Verify OpenAIChatSession invokes it, feeds tool output back, and records exactly 1 tool step with actor="ops".
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_openai_adapter.py -v`
Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `backend/app/core/adapters/openai_adapter.py` and export in `__init__.py`**

Key implementation details:
- Note on `support_demo_tools()`: `SupportTools` methods already have `@trace_tool`; to avoid double-recording tool spans, call underlying tool logic cleanly or record via `record_tool` only for unwrapped handlers / tool errors (e.g., invoke `SupportTools` methods directly when valid so `@trace_tool` records exact arguments, results, actor, and timing once; for custom `ToolSpec` handlers without `@trace_tool`, wrap invocation with timing + `record_tool(..., actor=spec.actor)`). Verify in test that `search_kb` appears exactly once in `result.steps`!
- Parse `tool_calls[i].function.arguments`: expect JSON object (`dict`); on `ValueError`/non-dict or unknown tool name, call `record_tool(name, {}, error=...)` and append `{"role": "tool", "tool_call_id": call_id, "content": json.dumps({"error": ...})}` to `messages`.
- Strip optional markdown code fences (````json ... ```` or ```` ... ````) before `json.loads` when `response_format == "json_object"`; on parse failure return the sanitized string (do not crash).
- When `max_tool_rounds` is exhausted and model still emitted `tool_calls`, send 1 final request **without `tools`**; if `content` is non-empty return it, else raise `RuntimeError("Model did not return a final response after exhausting tool rounds.")`.
- Cap response bytes at `512 * 1024`; mask `api_key` via `public_value(..., sensitive_literal=api_key)`.

- [ ] **Step 4: Run test to verify it passes**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_openai_adapter.py -v --basetemp=artifacts/pytest-tmp`
Expected: PASS (all 3 test functions pass).

- [ ] **Step 5: Commit**

```powershell
git add backend/app/core/adapters/openai_adapter.py backend/app/core/adapters/__init__.py tests/test_openai_adapter.py
git commit -m "Add OpenAI-compatible chat and tool-calling adapter"
```

---

### Task 4: Target Registry & Config Loader

**Files:**
- Create: `backend/app/core/adapters/registry.py`
- Modify: `backend/app/core/adapters/__init__.py`
- Test: `tests/test_target_registry.py`

**Interfaces:**
- Consumes: `Contract`, `TARGET_ID_PATTERN`, `TargetSummary` from `backend.app.models.trace`; `DemoAgent` from `backend.app.demo_agent`; `load_factory`, `configured_factory` from `python_adapter`; `HttpTargetConfig`, `build_http_factory`, `missing_http_env_vars` from `http_adapter`; `OpenAIChatTargetConfig`, `build_openai_factory`, `missing_openai_env_vars` from `openai_adapter`.
- Produces (`backend.app.core.adapters.registry` & re-exported in `__init__.py`):
  - `TargetConfigError(ValueError)` — invalid/missing targets file or reserved ID override.
  - `TargetNotFoundError(ValueError)` — unknown target ID requested.
  - `PythonTargetConfig(Contract)`: `type: Literal["python"] = "python"`, `title: str | None = None`, `description: str = ""`, `factory: str`, `kwargs: dict[str, JsonValue] = Field(default_factory=dict)`.
  - `TargetsFile(Contract)`: `version: Literal[1] = 1`, `targets: dict[str, Annotated[PythonTargetConfig | HttpTargetConfig | OpenAIChatTargetConfig, Field(discriminator="type")]] = Field(default_factory=dict)` — validates target IDs against `TARGET_ID_PATTERN` and rejects reserved IDs `{"demo", "demo-regression"}`.
  - `TargetRegistry`:
    - `list_summaries() -> list[TargetSummary]` — returns built-ins (`demo`, `demo-regression`, and legacy `custom` unless overridden in config) followed by configured targets, with `configured` and safe `status_hint` (never exposing URLs, module paths, or secret values).
    - `resolve_factory(target_id: str) -> Callable[[], AgentSession]` — returns factory or raises `TargetNotFoundError` / `ValueError`.
  - `load_registry(path: str | Path | None = None) -> TargetRegistry` — resolves `path` or `os.getenv("HARNESS_TARGETS_FILE")`; if non-empty, reads & validates JSON strictly (raising `TargetConfigError` on missing file, invalid JSON, or schema error).

- [ ] **Step 1: Write failing tests in `tests/test_target_registry.py`**

Cover config loading, reserved IDs, `custom` override/fallback, hot-reload, and Review Focus #1 & #4:
```python
import json
import pytest
from backend.app.core.adapters import TargetConfigError, TargetNotFoundError, load_registry


def test_default_registry_contains_builtins_and_custom_status(monkeypatch):
    monkeypatch.delenv("HARNESS_TARGETS_FILE", raising=False)
    monkeypatch.delenv("HARNESS_AGENT_FACTORY", raising=False)
    reg = load_registry()
    by_id = {t.id: t for t in reg.list_summaries()}
    assert set(by_id) == {"demo", "demo-regression", "custom"}
    assert by_id["demo"].configured is True and by_id["custom"].configured is False
    assert reg.resolve_factory("demo")() is not None
    with pytest.raises(TargetNotFoundError):
        reg.resolve_factory("unknown-agent")


def test_registry_loads_all_three_types_sanitizes_and_reloads(tmp_path, monkeypatch):
    monkeypatch.delenv("MISSING_OPENAI_KEY", raising=False)
    monkeypatch.setenv("HTTP_AUTH_TOK", "Bearer super-secret-hdr")
    path = tmp_path / "targets.json"
    path.write_text(json.dumps({
        "version": 1,
        "targets": {
            "py-bot": {"type": "python", "title": "Py Bot", "factory": "collections:deque", "kwargs": {"maxlen": 2}},
            "http-bot": {"type": "http", "url": "https://secret.internal/eval", "headers": {"Authorization": "env:HTTP_AUTH_TOK"}},
            "llm-bot": {"type": "openai_chat", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini", "api_key_env": "MISSING_OPENAI_KEY"},
        },
    }), encoding="utf-8")
    reg = load_registry(path)
    summaries = {t.id: t for t in reg.list_summaries()}
    assert summaries["py-bot"].kind == "python" and summaries["py-bot"].configured is True
    assert summaries["http-bot"].kind == "http" and summaries["http-bot"].configured is True
    assert summaries["llm-bot"].kind == "openai_chat" and summaries["llm-bot"].model == "gpt-4o-mini"
    assert summaries["llm-bot"].configured is False and "MISSING_OPENAI_KEY" in summaries["llm-bot"].status_hint
    dumped = json.dumps([t.model_dump() for t in reg.list_summaries()])
    assert "secret.internal" not in dumped and "super-secret-hdr" not in dumped and "collections:deque" not in dumped
    assert reg.resolve_factory("py-bot")().maxlen == 2


def test_registry_rejects_missing_file_and_reserved_ids(tmp_path):
    with pytest.raises(TargetConfigError):
        load_registry(tmp_path / "does-not-exist.json")
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"version": 1, "targets": {"demo": {"type": "python", "factory": "collections:deque"}}}), encoding="utf-8")
    with pytest.raises(TargetConfigError, match="reserved"):
        load_registry(bad)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_target_registry.py -v`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `backend/app/core/adapters/registry.py` and re-export in `__init__.py`**

Implement `TargetConfigError`, `TargetNotFoundError`, `PythonTargetConfig`, `TargetsFile`, `TargetRegistry`, and `load_registry`. Ensure `custom` in `targets.json` overrides the legacy `HARNESS_AGENT_FACTORY` entry cleanly, while `demo` and `demo-regression` always raise `TargetConfigError("Target ID '...' is reserved.")`.

- [ ] **Step 4: Run test to verify it passes**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_target_registry.py -v --basetemp=artifacts/pytest-tmp`
Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add backend/app/core/adapters/registry.py backend/app/core/adapters/__init__.py tests/test_target_registry.py
git commit -m "Add operator-managed JSON target registry"
```

---

### Task 5: FastAPI `/api/targets`, `/api/runs` Resolution & Pytest CLI Integration

**Files:**
- Modify: `backend/app/main.py:11-158`
- Modify: `plugins/pytest_harness.py:11-90`
- Create: `tests/test_targets_api.py`
- Modify: `tests/test_pytest_gate.py`

**Interfaces:**
- Consumes: `TargetConfigError`, `TargetNotFoundError`, `load_registry` from `backend.app.core.adapters`; `TargetSummary` from `backend.app.models.trace`.
- Produces:
  - `backend.app.main.create_app(*, database_url=None, dataset_path=None, targets_path=None) -> FastAPI`
  - `GET /api/targets -> list[TargetSummary]` (returns `503` if configured targets file cannot be loaded/parsed).
  - `POST /api/runs`: resolves `options.agent` via `load_registry(self.targets_path).resolve_factory(options.agent)` — returns `503` on `TargetConfigError`, `422` on `TargetNotFoundError` or `ValueError` (e.g. missing env var or unconfigured `custom`).
  - `plugins/pytest_harness.py`: `--eval-targets` CLI option (default `None`, falls back to `HARNESS_TARGETS_FILE`), `--eval-agent` without hardcoded `choices`, validates target resolution in `get_gate()` / `_harness_batch` raising `pytest.UsageError` on config/unknown target error.

- [ ] **Step 1: Write failing tests in `tests/test_targets_api.py` and `tests/test_pytest_gate.py`**

In `tests/test_targets_api.py`, test:
- `GET /api/targets` returns built-in + configured targets without secrets/URLs, and reflects edits to `targets.json` on the next request without restarting the app (Review Focus #1, #4).
- `POST /api/runs` succeeds (`202` → `completed`, `pass_rate == 1.0`) for a `python` target registered in `targets.json` (e.g., `backend.app.demo_agent:DemoAgent`), returns `422` for unknown target ID and for unconfigured target missing an env var (Review Focus #5), and returns `503` when `targets_path` points to a corrupt/missing file (Review Focus #4).

In `tests/test_pytest_gate.py`, add `test_gate_runs_registered_target_from_targets_file(tmp_path)`:
- Write a temp `targets.json` registering `"custom-demo"` (`{"type": "python", "factory": "backend.app.demo_agent:DemoAgent"}`) and run pytest subprocess with `--eval-targets <path> --eval-agent=custom-demo --min-pass-rate=1.0`, asserting exit code `0`, plus verify an unknown `--eval-agent=no-such-target` exits with usage error (`4`).

- [ ] **Step 2: Run tests to verify they fail**

Run: `.\.venv\Scripts\python.exe -m pytest tests/test_targets_api.py tests/test_pytest_gate.py -v --basetemp=artifacts/pytest-tmp`
Expected: FAIL (`404` on `/api/targets`, `create_app` unexpected keyword `targets_path`, pytest `--eval-targets` unrecognized).

- [ ] **Step 3: Update `backend/app/main.py` and `plugins/pytest_harness.py`**

In `backend/app/main.py`:
- Pass `targets_path: Path | str | None = None` into `create_app` and `Jobs`.
- Add `@app.get("/api/targets", response_model=list[TargetSummary])` loading via `await asyncio.to_thread(load_registry, app.state.jobs.targets_path)` (mapping `TargetConfigError` to `HTTPException(503, str(exc))`).
- In `Jobs.submit`, resolve factory via `await asyncio.to_thread(lambda: load_registry(self.targets_path).resolve_factory(options.agent))`, mapping `TargetConfigError` → `503`, `(TargetNotFoundError, ValueError)` → `422`.

In `plugins/pytest_harness.py`:
- Remove `choices=["demo", "demo-regression", "custom"]` from `--eval-agent`.
- Add `group.addoption("--eval-targets", default=None, metavar="JSON", help="Path to targets.json (defaults to HARNESS_TARGETS_FILE).")`.
- Store resolved `targets_path` on `Gate` and resolve `factory = load_registry(gate.targets_path).resolve_factory(gate.options.agent)` (converting `TargetConfigError`, `TargetNotFoundError`, `ValueError` into `pytest.UsageError` in `get_gate` when explicit gate/report or in `_harness_batch`).

- [ ] **Step 4: Run full backend test suite**

Run: `.\.venv\Scripts\python.exe -m pytest -q --basetemp=artifacts/pytest-tmp --min-pass-rate=0.85`
Expected: PASS (all existing + new tests pass, 1 skipped PostgreSQL if unset, Agent gate PASS 6/6).

- [ ] **Step 5: Commit**

```powershell
git add backend/app/main.py plugins/pytest_harness.py tests/test_targets_api.py tests/test_pytest_gate.py
git commit -m "Expose /api/targets and support registered targets in API and pytest"
```

---

### Task 6: Frontend Dynamic Target Drawer, Example Config & Documentation

**Files:**
- Modify: `frontend/src/api.ts:3-103`
- Modify: `frontend/src/ui.tsx:235-411`
- Modify: `frontend/src/styles.css`
- Create: `targets.example.json`
- Modify: `docker-compose.yml:20-30`
- Modify: `README.md`

**Interfaces:**
- Consumes: `GET /api/targets -> TargetSummary[]` and `POST /api/runs` with `agent: string` from Task 5.
- Produces:
  - `frontend/src/api.ts`: `export type Agent = string;`, `export type TargetKind = "builtin" | "python" | "http" | "openai_chat";`, `export interface TargetSummary { id: string; kind: TargetKind; title: string; description: string; model: string | null; configured: boolean; status_hint: string; }`.
  - `frontend/src/ui.tsx`: `NewRunDrawer` fetches `useResource<TargetSummary[]>("/targets")`, displays scrollable target cards with kind badge (`内置` / `Python` / `HTTP` / `OpenAI`), optional `model` pill, `description`, and `status_hint` when `configured === false` (disabling the submit button when the selected target is unconfigured); auto-updates `version` to `<id>-v1` only while the user hasn't manually edited the version input.
  - `targets.example.json`: valid `TargetsFile` (`version: 1`) containing runnable examples for `support-gpt4o` (`openai_chat` + `support_demo` + complete golden-case JSON prompt), `business-http` (`http`), and `local-python` (`python`).

- [ ] **Step 1: Update `frontend/src/api.ts`, `frontend/src/ui.tsx`, and `frontend/src/styles.css`**

- Update types in `frontend/src/api.ts`.
- Refactor `NewRunDrawer` in `frontend/src/ui.tsx` to load `/targets` via `useResource<TargetSummary[]>("/targets")`, keep a graceful built-in fallback only while loading if needed or show a clean loading/error state with retry, disable submit if `!selectedTarget.configured` (Review Focus #5), and track `versionTouched` state so switching targets updates `version` cleanly without overwriting user edits.
- Add minimal Zinc-themed styles in `frontend/src/styles.css` for `.agent-cards` max-height scroll container, `.target-meta` kind/model chips, and `.agent-option.unconfigured` hint state.

- [ ] **Step 2: Create `targets.example.json` and update `docker-compose.yml` & `README.md`**

- Create `targets.example.json` and verify it parses cleanly with `load_registry("targets.example.json")`.
- Add `HARNESS_TARGETS_FILE: ${HARNESS_TARGETS_FILE:-}` to `api.environment` in `docker-compose.yml`.
- Update `README.md`: add `GET /api/targets` to API table, document `HARNESS_TARGETS_FILE` / `--eval-targets`, HTTP Agent request/response contract, and `openai_chat` + `support_demo` quickstart.

- [ ] **Step 3: Add a quick regression test verifying `targets.example.json` parses cleanly**

Add `test_example_targets_file_is_valid` in `tests/test_target_registry.py` asserting `load_registry(Path(__file__).resolve().parents[1] / "targets.example.json")` loads all 3 target types (`openai_chat`, `http`, `python`) without error.

- [ ] **Step 4: Run full verification (backend pytest + frontend typecheck & build)**

Run:
1. `.\.venv\Scripts\python.exe -m pytest -q --basetemp=artifacts/pytest-tmp --min-pass-rate=0.85`
2. `Set-Location frontend; npm run build`
3. Remove `artifacts/pytest-tmp` after verification.
Expected: Both commands exit `0` with zero failures and zero TypeScript/Vite errors.

- [ ] **Step 5: Commit**

```powershell
git add frontend/src/api.ts frontend/src/ui.tsx frontend/src/styles.css targets.example.json docker-compose.yml README.md tests/test_target_registry.py
git commit -m "Wire dynamic target selector in workbench and document multi-target config"
```
