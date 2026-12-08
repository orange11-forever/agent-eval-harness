import asyncio
import json
import sys
import types

import httpx
import pytest
from pydantic import ValidationError

from backend.app.core.adapters import (
    OpenAIChatSession,
    OpenAIChatTargetConfig,
    ToolSpec,
    build_openai_factory,
    missing_openai_env_vars,
    support_demo_tools,
)
from backend.app.core.runner import Runner, TransientAgentError
from backend.app.models.trace import Expectations, ExpectedTool, GoldenCase, RunOptions


def test_openai_config_validation_and_missing_env_vars(monkeypatch):
    with pytest.raises(ValidationError):
        OpenAIChatTargetConfig(base_url="ftp://api.example.test/v1", model="gpt-4o-mini")
    with pytest.raises(ValidationError):
        OpenAIChatTargetConfig(base_url="https://", model="gpt-4o-mini")
    with pytest.raises(ValidationError):
        OpenAIChatTargetConfig(base_url="https://user:pass@api.example.test/v1", model="gpt-4o-mini")
    with pytest.raises(ValidationError):
        OpenAIChatTargetConfig(base_url="https://api.example.test/v1", model="   ")
    with pytest.raises(ValidationError):
        OpenAIChatTargetConfig(base_url="https://api.example.test/v1", model="m", api_key_env="123BAD")
    with pytest.raises(ValidationError):
        OpenAIChatTargetConfig(base_url="https://api.example.test/v1", model="m", api_key_env="")
    with pytest.raises(ValidationError):
        OpenAIChatTargetConfig(base_url="https://api.example.test/v1", model="m", toolset="os.system")
    with pytest.raises(ValidationError):
        OpenAIChatTargetConfig(base_url="https://api.example.test/v1", model="m", toolset="")
    with pytest.raises(ValidationError):
        OpenAIChatTargetConfig(base_url="https://api.example.test/v1", model="m", max_tool_rounds=21)
    with pytest.raises(ValidationError):
        OpenAIChatTargetConfig(base_url="https://api.example.test/v1", model="m", temperature=2.5)
    with pytest.raises(ValidationError):
        OpenAIChatTargetConfig(base_url="https://api.example.test/v1", model="m", timeout_s=0)
    with pytest.raises(ValidationError):
        OpenAIChatTargetConfig(base_url="https://api.example.test/v1", model="m", timeout_s=601)
    assert OpenAIChatTargetConfig(base_url="https://api.example.test/v1", model="m", timeout_s=15).timeout_s == 15.0

    no_key_cfg = OpenAIChatTargetConfig(base_url="http://127.0.0.1:11434/v1", model="qwen2.5")
    assert missing_openai_env_vars(no_key_cfg) == []

    monkeypatch.delenv("MISSING_OPENAI_KEY", raising=False)
    key_cfg = OpenAIChatTargetConfig(
        base_url="https://api.example.test/v1",
        model="gpt-4o-mini",
        api_key_env="MISSING_OPENAI_KEY",
    )
    assert missing_openai_env_vars(key_cfg) == ["MISSING_OPENAI_KEY"]
    with pytest.raises(ValueError, match="MISSING_OPENAI_KEY"):
        build_openai_factory(key_cfg)

    monkeypatch.setenv("MISSING_OPENAI_KEY", "   ")
    assert missing_openai_env_vars(key_cfg) == ["MISSING_OPENAI_KEY"]
    with pytest.raises(ValueError, match="MISSING_OPENAI_KEY"):
        build_openai_factory(key_cfg)

    monkeypatch.setenv("MISSING_OPENAI_KEY", "sk-valid-key-123456")
    assert missing_openai_env_vars(key_cfg) == []

    bad_toolset_cfg = OpenAIChatTargetConfig(
        base_url="http://127.0.0.1:11434/v1",
        model="qwen2.5",
        toolset="nonexistent_pkg_xyz_123:build_tools",
    )
    with pytest.raises(ValueError, match="could not be imported"):
        build_openai_factory(bad_toolset_cfg)


def test_support_demo_tools_schemas_and_fresh_state():
    first = support_demo_tools()
    second = support_demo_tools()
    assert [spec.name for spec in first] == ["search_kb", "get_ticket", "create_ticket"]
    assert {spec.name: spec.actor for spec in first} == {
        "search_kb": "knowledge-base",
        "get_ticket": "ticket-desk",
        "create_ticket": "ticket-desk",
    }
    for spec in first:
        assert spec.parameters["additionalProperties"] is False
        assert isinstance(spec.parameters["required"], list) and len(spec.parameters["required"]) == 1

    created = asyncio.run(first[2].handler(topic="vpn"))
    assert created["ticket_id"] == "INC-101"
    assert asyncio.run(first[1].handler(ticket_id="INC-101")) is not None
    assert asyncio.run(second[1].handler(ticket_id="INC-101")) is None


def test_openai_support_demo_tool_loop_and_json_output(monkeypatch):
    monkeypatch.setenv("TEST_OPENAI_KEY", "sk-live-secret-token-123456")
    requests = []
    urls = []
    auth_headers = []

    def handler(req: httpx.Request) -> httpx.Response:
        urls.append(str(req.url))
        auth_headers.append(req.headers.get("authorization"))
        body = json.loads(req.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "search_kb",
                                            "arguments": '{"topic":"vpn"}',
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 12},
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "reasoning_content": "private chain of thought",
                            "content": '```json\n{"action":"answer","answer":"Use Self Service > Reset VPN (sk-live-secret-token-123456)","ticket_id":null}\n```',
                        },
                    }
                ],
                "usage": {"prompt_tokens": 80, "completion_tokens": 25},
            },
        )

    cfg = OpenAIChatTargetConfig(
        base_url="https://api.example.test/v1/",
        model="gpt-4o-mini",
        api_key_env="TEST_OPENAI_KEY",
        system_prompt="Return JSON.",
        response_format="json_object",
        toolset="support_demo",
    )
    factory = build_openai_factory(cfg, transport=httpx.MockTransport(handler))
    assert isinstance(factory(), OpenAIChatSession)

    case = GoldenCase(
        id="vpn_reset",
        title="VPN reset",
        category="kb",
        turns=["How do I reset VPN?"],
        expected=Expectations(
            answer_pattern="Self Service > Reset VPN",
            output_schema={"type": "object", "required": ["action", "answer", "ticket_id"]},
            tools=[ExpectedTool(name="search_kb", arguments={"topic": "vpn"})],
        ),
    )
    result = asyncio.run(
        Runner(RunOptions(agent="gpt-test", retries=0), agent_factory=factory).run_case(case)
    )
    assert result.status == "passed"
    assert urls == [
        "https://api.example.test/v1/chat/completions",
        "https://api.example.test/v1/chat/completions",
    ]
    assert auth_headers == [
        "Bearer sk-live-secret-token-123456",
        "Bearer sk-live-secret-token-123456",
    ]
    assert requests[0]["messages"][0] == {"role": "system", "content": "Return JSON."}
    assert requests[0]["response_format"] == {"type": "json_object"} and "tools" in requests[0]
    assert requests[1]["response_format"] == {"type": "json_object"} and "tools" in requests[1]
    assert requests[1]["messages"][-1]["role"] == "tool"
    assert requests[1]["messages"][-1]["tool_call_id"] == "call_1"
    tool_steps = [s for s in result.steps if s.kind == "tool"]
    assert len(tool_steps) == 1
    assert tool_steps[0].actor == "knowledge-base"
    assert result.input_tokens == 130 and result.output_tokens == 37
    dumped = json.dumps(result.model_dump(mode="json"))
    assert "sk-live-secret-token-123456" not in dumped and "private chain of thought" not in dumped


def test_openai_malformed_tool_args_unknown_tool_and_max_rounds_wrapup():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "c1",
                                        "type": "function",
                                        "function": {"name": "search_kb", "arguments": "{bad json"},
                                    },
                                    {
                                        "id": "c2",
                                        "type": "function",
                                        "function": {"name": "no_such_tool", "arguments": "{}"},
                                    },
                                ],
                            },
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "Recovered final answer",
                        },
                    }
                ]
            },
        )

    cfg = OpenAIChatTargetConfig(
        base_url="http://127.0.0.1:11434/v1",
        model="qwen2.5",
        max_tool_rounds=1,
        toolset="support_demo",
    )
    factory = build_openai_factory(cfg, transport=httpx.MockTransport(handler))
    case = GoldenCase(
        id="recover",
        title="Recover",
        category="tool",
        turns=["help"],
        expected=Expectations(answer_pattern="Recovered"),
    )
    result = asyncio.run(
        Runner(RunOptions(agent="qwen", retries=0), agent_factory=factory).run_case(case)
    )
    assert result.status == "passed"
    assert "tools" in calls[0] and "tools" not in calls[1]
    assert "response_format" not in calls[0]
    tool_steps = [s for s in result.steps if s.kind == "tool"]
    assert len(tool_steps) == 2 and all(s.tool is not None and s.tool.error is not None for s in tool_steps)


def test_openai_wrapup_empty_content_and_zero_tool_rounds():
    seen_exhausted = []

    def empty_wrapup_handler(req: httpx.Request) -> httpx.Response:
        seen_exhausted.append(json.loads(req.content))
        if len(seen_exhausted) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "c1",
                                        "type": "function",
                                        "function": {"name": "search_kb", "arguments": '{"topic":"vpn"}'},
                                    }
                                ],
                            },
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": None},
                    }
                ]
            },
        )

    cfg_exhausted = OpenAIChatTargetConfig(
        base_url="http://127.0.0.1:11434/v1",
        model="qwen2.5",
        max_tool_rounds=1,
        toolset="support_demo",
    )
    session_exhausted = build_openai_factory(
        cfg_exhausted, transport=httpx.MockTransport(empty_wrapup_handler)
    )()
    with pytest.raises(RuntimeError, match="exhausting tool rounds"):
        asyncio.run(session_exhausted.respond("hi"))
    assert "tools" in seen_exhausted[0] and "tools" not in seen_exhausted[1]

    seen_zero = []

    def zero_rounds_handler(req: httpx.Request) -> httpx.Response:
        seen_zero.append(json.loads(req.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Direct answer"},
                    }
                ]
            },
        )

    cfg_zero = OpenAIChatTargetConfig(
        base_url="http://127.0.0.1:11434/v1",
        model="qwen2.5",
        max_tool_rounds=0,
        toolset="support_demo",
    )
    reply = asyncio.run(
        build_openai_factory(cfg_zero, transport=httpx.MockTransport(zero_rounds_handler))().respond(
            "hi"
        )
    )
    assert reply == "Direct answer"
    assert len(seen_zero) == 1 and "tools" not in seen_zero[0]


def test_openai_error_mapping():
    cfg = OpenAIChatTargetConfig(base_url="https://api.example.test/v1", model="m")
    for exc_or_code, expected in [
        (httpx.ReadTimeout("t"), TimeoutError),
        (httpx.ConnectError("refused"), TransientAgentError),
        (httpx.DecodingError("corrupt gzip"), ValueError),
        (408, TimeoutError),
        (504, TimeoutError),
        (429, TransientAgentError),
        (500, TransientAgentError),
        (502, TransientAgentError),
        (503, TransientAgentError),
        (401, ValueError),
    ]:
        def h(_, target=exc_or_code):
            if isinstance(target, Exception):
                raise target
            return httpx.Response(target, text="secret-upstream-error-body")

        with pytest.raises(expected) as exc_info:
            asyncio.run(build_openai_factory(cfg, transport=httpx.MockTransport(h))().respond("hi"))
        assert "secret-upstream-error-body" not in str(exc_info.value)

    huge = build_openai_factory(
        cfg,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=b"{" + b"a" * (513 * 1024) + b"}")
        ),
    )()
    with pytest.raises(ValueError, match="Oversized"):
        asyncio.run(huge.respond("hi"))

    bad_json = build_openai_factory(
        cfg, transport=httpx.MockTransport(lambda _: httpx.Response(200, text="<html>bad</html>"))
    )()
    with pytest.raises(ValueError):
        asyncio.run(bad_json.respond("hi"))


def test_openai_custom_toolset_factory_records_async_tool(monkeypatch):
    mod = types.ModuleType("_test_custom_toolset_mod")

    async def async_ping(host: str) -> dict[str, str]:
        return {"host": host, "status": "ok"}

    def build_tools() -> list[ToolSpec]:
        return [
            ToolSpec(
                name="ping",
                description="Ping a host",
                parameters={"type": "object", "properties": {"host": {"type": "string"}}, "required": ["host"]},
                handler=async_ping,
                actor="ops",
            )
        ]

    mod.build_tools = build_tools
    monkeypatch.setitem(sys.modules, "_test_custom_toolset_mod", mod)
    step = {"n": 0}

    def handler(_: httpx.Request) -> httpx.Response:
        step["n"] += 1
        if step["n"] == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "t1",
                                        "type": "function",
                                        "function": {"name": "ping", "arguments": '{"host":"db1"}'},
                                    }
                                ],
                            },
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "db1 is ok"},
                    }
                ]
            },
        )

    cfg = OpenAIChatTargetConfig(
        base_url="http://127.0.0.1:11434/v1",
        model="qwen2.5",
        toolset="_test_custom_toolset_mod:build_tools",
    )
    factory = build_openai_factory(cfg, transport=httpx.MockTransport(handler))
    case = GoldenCase(
        id="custom_tool",
        title="Custom tool",
        category="ops",
        turns=["Check db1"],
        expected=Expectations(
            answer_pattern="db1 is ok",
            tools=[ExpectedTool(name="ping", arguments={"host": "db1"})],
        ),
    )
    result = asyncio.run(
        Runner(RunOptions(agent="ops-llm", retries=0), agent_factory=factory).run_case(case)
    )
    assert result.status == "passed"
    tool_steps = [s for s in result.steps if s.kind == "tool"]
    assert (
        len(tool_steps) == 1
        and tool_steps[0].actor == "ops"
        and tool_steps[0].tool is not None
        and tool_steps[0].tool.result == {"host": "db1", "status": "ok"}
    )


def test_openai_multiturn_redaction_and_invalid_json_fallback(monkeypatch):
    monkeypatch.setenv("CUSTOM_OPENAI_KEY", "opaque-secret-literal-9876")
    seen_messages = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen_messages.append(body["messages"])
        turn_num = len(seen_messages)
        if turn_num == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "<think>hidden reasoning one</think>{\"action\":\"clarify\",\"answer\":\"Ticket ID? (opaque-secret-literal-9876)\"}",
                            },
                        }
                    ]
                },
            )
        if turn_num == 2:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "reasoning_content": "hidden tool thought",
                                "content": "<think>before tool</think>",
                                "tool_calls": [
                                    {
                                        "id": "call_get",
                                        "type": "function",
                                        "function": {
                                            "name": "get_ticket",
                                            "arguments": '{"ticket_id":"INC-100","extra":"opaque-secret-literal-9876"}',
                                        },
                                    }
                                ],
                            },
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "not valid json opaque-secret-literal-9876",
                        },
                    }
                ]
            },
        )

    cfg = OpenAIChatTargetConfig(
        base_url="https://api.example.test/v1",
        model="deepseek-chat",
        api_key_env="CUSTOM_OPENAI_KEY",
        response_format="json_object",
        toolset="support_demo",
    )
    factory = build_openai_factory(cfg, transport=httpx.MockTransport(handler))
    case = GoldenCase(
        id="multi_turn_redact",
        title="Multi-turn redact",
        category="kb",
        turns=["Check ticket", "INC-100"],
        expected=Expectations(
            output_schema={"type": "object", "required": ["action"]},
            tools=[ExpectedTool(name="get_ticket")],
        ),
    )
    result = asyncio.run(
        Runner(RunOptions(agent="ds-test", retries=0), agent_factory=factory).run_case(case)
    )
    assert result.status == "failed"
    assert result.output == "not valid json [redacted]"
    # Multi-turn history did not inject an implicit system prompt and omitted reasoning_content
    assert seen_messages[0] == [{"role": "user", "content": "Check ticket"}]
    assert seen_messages[1][0] == {"role": "user", "content": "Check ticket"}
    assert seen_messages[1][1]["role"] == "assistant"
    assert seen_messages[1][2] == {"role": "user", "content": "INC-100"}
    assert "reasoning_content" not in seen_messages[2][3]
    tool_steps = [s for s in result.steps if s.kind == "tool"]
    assert len(tool_steps) == 1 and tool_steps[0].tool is not None
    assert tool_steps[0].tool.error is not None
    assert tool_steps[0].tool.arguments == {"ticket_id": "INC-100", "extra": "[redacted]"}
    dumped = json.dumps(result.model_dump(mode="json"))
    assert "opaque-secret-literal-9876" not in dumped
    assert "hidden reasoning one" not in dumped
    assert "hidden tool thought" not in dumped
    assert "before tool" not in dumped


def test_openai_tool_keyerror_and_non_dict_args_recovery():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "k1",
                                        "type": "function",
                                        "function": {"name": "search_kb", "arguments": '{"topic":"wifi"}'},
                                    },
                                    {
                                        "id": "k2",
                                        "type": "function",
                                        "function": {"name": "search_kb", "arguments": "[1, 2]"},
                                    },
                                ],
                            },
                        }
                    ]
                },
            )
        if len(calls) == 2:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "k3",
                                        "type": "function",
                                        "function": {"name": "search_kb", "arguments": '{"topic":"vpn"}'},
                                    }
                                ],
                            },
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "Open Self Service > Reset VPN.",
                        },
                    }
                ]
            },
        )

    cfg = OpenAIChatTargetConfig(
        base_url="http://127.0.0.1:11434/v1",
        model="qwen2.5",
        toolset="support_demo",
    )
    factory = build_openai_factory(cfg, transport=httpx.MockTransport(handler))
    case = GoldenCase(
        id="recover_keyerror",
        title="Recover KeyError",
        category="tool",
        turns=["Reset VPN"],
        expected=Expectations(answer_pattern="Reset VPN"),
    )
    result = asyncio.run(
        Runner(RunOptions(agent="qwen", retries=0), agent_factory=factory).run_case(case)
    )
    assert result.status == "passed"
    tool_steps = [s for s in result.steps if s.kind == "tool"]
    assert len(tool_steps) == 3
    assert tool_steps[0].tool is not None and "KeyError" in (tool_steps[0].tool.error or "")
    assert tool_steps[1].tool is not None and tool_steps[1].tool.error is not None
    assert tool_steps[2].tool is not None and tool_steps[2].tool.error is None
    assert tool_steps[2].tool.result == {
        "topic": "vpn",
        "instructions": "Open Self Service > Reset VPN to reset your VPN connection.",
    }


def test_openai_tool_arguments_with_private_block_marker_do_not_crash():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(json.loads(req.content))
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "b1",
                                        "type": "function",
                                        "function": {
                                            "name": "search_kb",
                                            "arguments": '{"type":"analysis","topic":"vpn"}',
                                        },
                                    },
                                    {
                                        "id": "b2",
                                        "type": "function",
                                        "function": {
                                            "name": "unknown_tool",
                                            "arguments": '{"channel":"analysis"}',
                                        },
                                    },
                                ],
                            },
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "Recovered after redacted tool args.",
                        },
                    }
                ]
            },
        )

    cfg = OpenAIChatTargetConfig(
        base_url="http://127.0.0.1:11434/v1",
        model="qwen2.5",
        toolset="support_demo",
    )
    factory = build_openai_factory(cfg, transport=httpx.MockTransport(handler))
    case = GoldenCase(
        id="private_block_tool_args",
        title="Private block tool args",
        category="tool",
        turns=["help"],
        expected=Expectations(answer_pattern="Recovered"),
    )
    result = asyncio.run(
        Runner(RunOptions(agent="qwen", retries=0), agent_factory=factory).run_case(case)
    )
    assert result.status == "passed"
    tool_steps = [s for s in result.steps if s.kind == "tool"]
    assert len(tool_steps) == 2
    assert tool_steps[0].tool is not None and tool_steps[0].tool.arguments == {}
    assert tool_steps[0].tool.error is not None
    assert tool_steps[1].tool is not None and tool_steps[1].tool.arguments == {}
    assert tool_steps[1].tool.error is not None


def test_openai_adapter_respects_runner_timeout_budget_and_config_cap():
    seen_timeouts = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_timeouts.append(req.extensions.get("timeout"))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "ok"},
                    }
                ]
            },
        )

    case = GoldenCase(
        id="openai_timeout",
        title="OpenAI timeout",
        category="llm",
        turns=["ping"],
        expected=Expectations(answer_pattern="^ok$"),
    )

    cfg_default = OpenAIChatTargetConfig(base_url="https://api.example.test/v1", model="m")
    factory_default = build_openai_factory(cfg_default, transport=httpx.MockTransport(handler))
    res_default = asyncio.run(
        Runner(RunOptions(agent="gpt-test", timeout_s=120, retries=0), agent_factory=factory_default).run_case(case)
    )
    assert res_default.status == "passed"
    assert seen_timeouts[0]["read"] > 30 and 100 <= seen_timeouts[0]["read"] <= 120

    cfg_capped = OpenAIChatTargetConfig(
        base_url="https://api.example.test/v1", model="m", timeout_s=15
    )
    factory_capped = build_openai_factory(cfg_capped, transport=httpx.MockTransport(handler))
    res_capped = asyncio.run(
        Runner(RunOptions(agent="gpt-test", timeout_s=120, retries=0), agent_factory=factory_capped).run_case(case)
    )
    assert res_capped.status == "passed"
    assert seen_timeouts[1]["read"] == 15.0

    # Outside Runner, timeout_s=None falls back to the 30s default.
    assert asyncio.run(factory_default().respond("ping")) == "ok"
    assert seen_timeouts[2]["read"] == 30.0


