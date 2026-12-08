import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from backend.app.core.adapters import (
    HttpAgentSession,
    HttpTargetConfig,
    build_http_factory,
    missing_http_env_vars,
)
from backend.app.core.runner import Runner, TransientAgentError
from backend.app.models.trace import Expectations, ExpectedTool, GoldenCase, RunOptions


def test_http_config_rejects_bad_url_and_missing_env(monkeypatch):
    with pytest.raises(ValidationError):
        HttpTargetConfig(url="ftp://example.com/eval")
    with pytest.raises(ValidationError):
        HttpTargetConfig(url="https://user:pass@example.com/eval")
    with pytest.raises(ValidationError):
        HttpTargetConfig(url="https://")
    with pytest.raises(ValidationError):
        HttpTargetConfig(url="https://agent.local/turn", headers={"Authorization": "env:123BAD"})
    with pytest.raises(ValidationError):
        HttpTargetConfig(url="https://agent.local/turn", headers={"Authorization": "env:GOOD_KEY\n"})
    cfg = HttpTargetConfig(
        url="https://agent.local/turn",
        headers={"Authorization": "env:MISSING_HTTP_KEY", "X-Other": "env:MISSING_B", "X-Dup": "env:MISSING_HTTP_KEY"},
    )
    monkeypatch.delenv("MISSING_HTTP_KEY", raising=False)
    monkeypatch.setenv("MISSING_B", "   ")
    assert missing_http_env_vars(cfg) == ["MISSING_B", "MISSING_HTTP_KEY"]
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
                "decisions": ["Ask for ticket ID (super-secret-value-999)"],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            })
        return httpx.Response(200, json={
            "output": {"action": "lookup", "answer": "INC-100 is open", "ticket_id": "INC-100"},
            "decisions": [{"summary": "Lookup INC-100", "actor": "support"}],
            "tool_calls": [{
                "name": "get_ticket",
                "arguments": {"ticket_id": "INC-100"},
                "result": {"status": "open", "note": "literal-api-key-777", "echo": "super-secret-value-999"},
                "actor": "ticket-desk",
                "duration_ms": 4.5,
            }],
            "usage": {"input_tokens": 20, "output_tokens": 8, "source": "reported"},
            "extra_metadata": "ignored-cleanly",
        })

    cfg = HttpTargetConfig(
        url="https://agent.local/turn",
        headers={"Authorization": "env:HTTP_SECRET_TOK", "X-Api-Key": "literal-api-key-777"},
    )
    assert missing_http_env_vars(cfg) == []
    factory = build_http_factory(cfg, transport=httpx.MockTransport(handler))
    assert isinstance(factory(), HttpAgentSession)

    case = GoldenCase(
        id="http_multi", title="HTTP multi", category="http",
        turns=["Check my ticket", "INC-100"],
        expected=Expectations(
            answer_pattern="open",
            tools=[ExpectedTool(name="get_ticket", arguments={"ticket_id": "INC-100"})],
        ),
    )
    result = asyncio.run(Runner(RunOptions(agent="http-test", retries=0), agent_factory=factory).run_case(case))
    assert result.status == "passed"
    assert seen[0][0]["session_id"] == seen[1][0]["session_id"]
    assert seen[0][0]["evaluation_id"] == seen[1][0]["evaluation_id"]
    assert seen[0][0]["evaluation_id"] is not None
    assert seen[0][0]["turn"] == 1 and seen[1][0]["turn"] == 2
    assert seen[0][1]["authorization"] == "Bearer super-secret-value-999"
    assert seen[0][1]["x-api-key"] == "literal-api-key-777"
    assert seen[0][1]["x-idempotency-key"] == f"{seen[0][0]['evaluation_id']}:1"
    assert seen[1][1]["x-idempotency-key"] == f"{seen[1][0]['evaluation_id']}:2"
    assert result.input_tokens == 30 and result.output_tokens == 13
    serialized = json.dumps(result.model_dump(mode="json"))
    assert "super-secret-value-999" not in serialized
    assert "literal-api-key-777" not in serialized


def test_http_adapter_timeout_transient_and_oversized_errors():
    def timeout_handler(_):
        raise httpx.ReadTimeout("slow")

    cfg = HttpTargetConfig(url="https://agent.local/turn", timeout_s=5)
    with pytest.raises(TimeoutError):
        asyncio.run(build_http_factory(cfg, transport=httpx.MockTransport(timeout_handler))().respond("hi"))

    def transport_err_handler(_):
        raise httpx.ConnectError("refused")

    with pytest.raises(TransientAgentError):
        asyncio.run(build_http_factory(cfg, transport=httpx.MockTransport(transport_err_handler))().respond("hi"))

    def decoding_err_handler(_):
        raise httpx.DecodingError("corrupt gzip")

    with pytest.raises(ValueError, match="undecodable"):
        asyncio.run(build_http_factory(cfg, transport=httpx.MockTransport(decoding_err_handler))().respond("hi"))

    for code, exc_cls in [
        (408, TimeoutError),
        (504, TimeoutError),
        (429, TransientAgentError),
        (500, TransientAgentError),
        (502, TransientAgentError),
        (503, TransientAgentError),
        (401, ValueError),
    ]:
        session = build_http_factory(
            cfg, transport=httpx.MockTransport(lambda _, c=code: httpx.Response(c, text="<html>secret-body</html>"))
        )()
        with pytest.raises(exc_cls) as exc_info:
            asyncio.run(session.respond("hi"))
        assert "secret-body" not in str(exc_info.value)

    huge = build_http_factory(
        cfg, transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"{" + b"a" * (513 * 1024) + b"}"))
    )()
    with pytest.raises(ValueError, match="Oversized"):
        asyncio.run(huge.respond("hi"))

    bad_json = build_http_factory(
        cfg, transport=httpx.MockTransport(lambda _: httpx.Response(200, text="<html>not json</html>"))
    )()
    with pytest.raises(ValueError):
        asyncio.run(bad_json.respond("hi"))

    missing_output = build_http_factory(
        cfg, transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"decisions": ["ok"]}))
    )()
    with pytest.raises(ValueError):
        asyncio.run(missing_output.respond("hi"))


def test_http_adapter_omits_idempotency_header_outside_evaluation():
    seen_headers = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(200, json={"output": "ok"})

    cfg = HttpTargetConfig(url="https://agent.local/turn")
    session = build_http_factory(cfg, transport=httpx.MockTransport(handler))()
    reply = asyncio.run(session.respond("hello"))
    assert reply == "ok"
    assert "x-idempotency-key" not in seen_headers[0]


def test_http_adapter_redacts_secrets_in_tool_arguments_and_errors(monkeypatch):
    monkeypatch.setenv("HTTP_KEY_2", "Basic dXNlcjpwYXNzOTk5")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "output": "done dXNlcjpwYXNzOTk5",
            "tool_calls": [{
                "name": "call_partner",
                "arguments": {"header": "dXNlcjpwYXNzOTk5"},
                "error": "failed with Basic dXNlcjpwYXNzOTk5",
            }],
        })

    cfg = HttpTargetConfig(url="https://agent.local/turn", headers={"Authorization": "env:HTTP_KEY_2"})
    factory = build_http_factory(cfg, transport=httpx.MockTransport(handler))
    case = GoldenCase(
        id="http_redact_args",
        title="HTTP redact args",
        category="http",
        turns=["go"],
        expected=Expectations(
            answer_pattern="^done ",
            tools=[ExpectedTool(name="call_partner")],
        ),
    )
    result = asyncio.run(Runner(RunOptions(agent="http-test", retries=0), agent_factory=factory).run_case(case))
    assert result.status == "failed"
    assert result.output == "done [redacted]"
    tool_steps = [step for step in result.steps if step.kind == "tool"]
    assert len(tool_steps) == 1 and tool_steps[0].tool is not None
    assert tool_steps[0].tool.arguments == {"header": "[redacted]"}
    assert tool_steps[0].tool.error == "failed with [redacted]"
    serialized = json.dumps(result.model_dump(mode="json"))
    assert "dXNlcjpwYXNzOTk5" not in serialized


def test_http_adapter_respects_runner_timeout_budget_and_config_cap():
    seen_timeouts = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_timeouts.append(request.extensions.get("timeout"))
        return httpx.Response(200, json={"output": "ok"})

    case = GoldenCase(
        id="http_timeout",
        title="HTTP timeout",
        category="http",
        turns=["ping"],
        expected=Expectations(answer_pattern="^ok$"),
    )

    cfg_default = HttpTargetConfig(url="https://agent.local/turn")
    factory_default = build_http_factory(cfg_default, transport=httpx.MockTransport(handler))
    res_default = asyncio.run(
        Runner(RunOptions(agent="http-test", timeout_s=120, retries=0), agent_factory=factory_default).run_case(case)
    )
    assert res_default.status == "passed"
    assert seen_timeouts[0]["read"] > 30 and 100 <= seen_timeouts[0]["read"] <= 120

    cfg_capped = HttpTargetConfig(url="https://agent.local/turn", timeout_s=15)
    factory_capped = build_http_factory(cfg_capped, transport=httpx.MockTransport(handler))
    res_capped = asyncio.run(
        Runner(RunOptions(agent="http-test", timeout_s=120, retries=0), agent_factory=factory_capped).run_case(case)
    )
    assert res_capped.status == "passed"
    assert seen_timeouts[1]["read"] == 15.0

    # Outside Runner, timeout_s=None falls back to the 30s default.
    assert asyncio.run(factory_default().respond("ping")) == "ok"
    assert seen_timeouts[2]["read"] == 30.0
