"""OpenAI-compatible chat and tool-calling adapter with secret/CoT redaction."""

from __future__ import annotations

import inspect
import json
import math
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from time import perf_counter
from typing import Any, Literal, cast

import httpx
from pydantic import Field, JsonValue, field_validator

from backend.app.core.adapters.python_adapter import load_factory
from backend.app.core.runner import TransientAgentError
from backend.app.core.tracer import (
    current_remaining_timeout,
    public_value,
    record_tool,
    record_usage,
)
from backend.app.demo_agent.agent import SupportTools
from backend.app.models.trace import Contract


_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\Z")
_THINK_BLOCK_RE = re.compile(
    r"<(think(?:ing)?|analysis|reasoning|scratchpad)\b[^>]*>.*?(?:</\1\s*>|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_CODE_FENCE_RE = re.compile(
    r"^\s*```(?:json\b)?\s*(.*?)\s*```\s*\Z",
    re.IGNORECASE | re.DOTALL,
)
_PRIVATE_BLOCK_TYPES = frozenset(
    {
        "analysis",
        "reasoning",
        "reasoning_content",
        "reasoning_text",
        "redacted_thinking",
        "thinking",
    }
)
_MAX_RESPONSE_BYTES = 512 * 1024
_DEFAULT_TIMEOUT_S = 30.0


@dataclass
class ToolSpec:
    """OpenAI function-calling tool specification bound to a sync or async handler."""

    name: str
    description: str
    parameters: dict[str, JsonValue]
    handler: Callable[..., Any]
    actor: str = "agent"


def _unbound_support_method(method: Any, instance: SupportTools) -> Callable[..., Any]:
    # SupportTools methods carry @trace_tool; unwrap and re-bind so OpenAIChatSession
    # records each call once with secret redaction and catches invalid kwargs cleanly.
    raw = getattr(method.__func__, "__wrapped__", method.__func__)
    return raw.__get__(instance, type(instance))


def support_demo_tools() -> list[ToolSpec]:
    """Build per-session ToolSpec wrappers around a fresh SupportTools instance."""
    tools = SupportTools()
    return [
        ToolSpec(
            name="search_kb",
            description="Look up a support knowledge base article by topic (e.g. 'vpn').",
            parameters={
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "description": "Knowledge base topic to look up, such as 'vpn'.",
                    }
                },
                "required": ["topic"],
                "additionalProperties": False,
            },
            handler=_unbound_support_method(tools.search_kb, tools),
            actor="knowledge-base",
        ),
        ToolSpec(
            name="get_ticket",
            description="Look up an existing support ticket by ticket ID (e.g. 'INC-100').",
            parameters={
                "type": "object",
                "properties": {
                    "ticket_id": {
                        "type": "string",
                        "description": "Ticket identifier such as 'INC-100'.",
                    }
                },
                "required": ["ticket_id"],
                "additionalProperties": False,
            },
            handler=_unbound_support_method(tools.get_ticket, tools),
            actor="ticket-desk",
        ),
        ToolSpec(
            name="create_ticket",
            description="Create a new support ticket for the given topic.",
            parameters={
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "description": "Support topic for the new ticket.",
                    }
                },
                "required": ["topic"],
                "additionalProperties": False,
            },
            handler=_unbound_support_method(tools.create_ticket, tools),
            actor="ticket-desk",
        ),
    ]


def _is_valid_factory_spec(spec: str) -> bool:
    module_name, separator, attribute = spec.partition(":")
    return (
        bool(separator)
        and all(part.isidentifier() for part in module_name.split("."))
        and attribute.isidentifier()
    )


class OpenAIChatTargetConfig(Contract):
    """Operator-supplied configuration for an OpenAI-compatible chat target."""

    type: Literal["openai_chat"] = "openai_chat"
    title: str | None = None
    description: str = ""
    base_url: str
    model: str = Field(min_length=1)
    api_key_env: str | None = None
    system_prompt: str = ""
    temperature: float = Field(default=0.0, ge=0, le=2)
    max_tokens: int = Field(default=1024, ge=1, le=32768)
    max_tool_rounds: int = Field(default=6, ge=0, le=20)
    response_format: Literal["text", "json_object"] = "text"
    toolset: str | None = None
    timeout_s: float | None = Field(default=None, gt=0, le=600)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        try:
            parsed = httpx.URL(value)
        except httpx.InvalidURL as exc:
            raise ValueError("OpenAI target base_url is invalid.") from exc
        if parsed.scheme not in ("http", "https") or not parsed.host or parsed.userinfo:
            raise ValueError(
                "OpenAI target base_url must use http or https with a host and no userinfo."
            )
        return value

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("OpenAI target model must not be blank.")
        return value

    @field_validator("api_key_env")
    @classmethod
    def validate_api_key_env(cls, value: str | None) -> str | None:
        if value is not None and not _ENV_NAME_RE.match(value):
            raise ValueError(
                "api_key_env must be a valid environment variable name."
            )
        return value

    @field_validator("toolset")
    @classmethod
    def validate_toolset(cls, value: str | None) -> str | None:
        if value is None or value == "support_demo":
            return value
        if not _is_valid_factory_spec(value):
            raise ValueError(
                "toolset must be None, 'support_demo', or a module:factory specification."
            )
        return value


def missing_openai_env_vars(config: OpenAIChatTargetConfig) -> list[str]:
    """Return missing or blank environment variable names required by this target."""
    if config.api_key_env is not None and not os.getenv(config.api_key_env, "").strip():
        return [config.api_key_env]
    return []


def _resolve_api_key(config: OpenAIChatTargetConfig) -> str:
    missing = missing_openai_env_vars(config)
    if missing:
        raise ValueError(
            f"Missing required environment variable(s) for OpenAI target: {', '.join(missing)}."
        )
    if config.api_key_env is None:
        return ""
    return os.getenv(config.api_key_env, "").strip()


def _resolve_tool_factory(
    config: OpenAIChatTargetConfig,
) -> Callable[[], Iterable[ToolSpec]] | None:
    if config.toolset is None:
        return None
    if config.toolset == "support_demo":
        return support_demo_tools
    return cast(Callable[[], Iterable[ToolSpec]], load_factory(config.toolset))


def _nonfinite(_: str) -> None:
    raise ValueError("Nonfinite JSON number")


def _strip_thinking(text: str) -> str:
    return _THINK_BLOCK_RE.sub("", text)


def _sanitize_json(value: JsonValue, api_key: str) -> JsonValue:
    return (
        public_value(value, sensitive_literal=api_key)
        if api_key
        else public_value(value)
    )


def _sanitize_text(text: str, api_key: str) -> str:
    return cast(str, _sanitize_json(_strip_thinking(text), api_key))


def _to_json_safe(value: object, *, _seen: set[int] | None = None) -> JsonValue:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else "[non-JSON value]"
    seen = set() if _seen is None else _seen
    obj_id = id(value)
    if obj_id in seen:
        return "[non-JSON value]"
    if isinstance(value, (list, tuple)):
        seen.add(obj_id)
        try:
            return [_to_json_safe(item, _seen=seen) for item in value]
        finally:
            seen.discard(obj_id)
    if isinstance(value, dict):
        if any(not isinstance(k, str) for k in value):
            return "[non-JSON value]"
        seen.add(obj_id)
        try:
            return {
                k: _to_json_safe(v, _seen=seen) for k, v in value.items()
            }
        finally:
            seen.discard(obj_id)
    return "[non-JSON value]"


def _extract_content_text(raw_content: Any) -> str | None:
    if raw_content is None:
        return None
    if isinstance(raw_content, str):
        return _strip_thinking(raw_content)
    if isinstance(raw_content, list):
        parts: list[str] = []
        for item in raw_content:
            if not isinstance(item, dict):
                continue
            block_type = item.get("type")
            if (
                isinstance(block_type, str) and block_type in _PRIVATE_BLOCK_TYPES
            ) or item.get("channel") == "analysis":
                continue
            if block_type == "text" and isinstance(item.get("text"), str):
                parts.append(_strip_thinking(item["text"]))
        return "".join(parts)
    raise ValueError("OpenAI response message content has an unsupported format.")


def _valid_token_count(value: Any) -> int | None:
    if type(value) is int and value >= 0:
        return value
    return None


def _parse_json_object_output(text: str, api_key: str) -> JsonValue:
    cleaned = _strip_thinking(text)
    fenced = _CODE_FENCE_RE.match(cleaned)
    candidate = fenced.group(1).strip() if fenced else cleaned.strip()
    try:
        decoded = json.loads(candidate, parse_constant=_nonfinite)
    except (ValueError, RecursionError):
        return _sanitize_text(cleaned, api_key)
    return _sanitize_json(cast(JsonValue, decoded), api_key)


class OpenAIChatSession:
    """Per-evaluation stateful OpenAI-compatible chat and tool-calling session."""

    def __init__(
        self,
        config: OpenAIChatTargetConfig,
        *,
        api_key: str | None = None,
        tool_factory: Callable[[], Iterable[ToolSpec]] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._config = config
        self._api_key = _resolve_api_key(config) if api_key is None else api_key
        resolved_factory = (
            _resolve_tool_factory(config) if tool_factory is None else tool_factory
        )
        specs = list(resolved_factory()) if resolved_factory is not None else []
        tools_by_name: dict[str, ToolSpec] = {}
        for spec in specs:
            if not isinstance(spec, ToolSpec):
                raise ValueError("Custom toolset factory must return ToolSpec items.")
            if spec.name in tools_by_name:
                raise ValueError(f"Duplicate tool name '{spec.name}' in toolset.")
            tools_by_name[spec.name] = spec

        self._tools = specs
        self._tools_by_name = tools_by_name
        self._tool_schemas: list[dict[str, JsonValue]] = [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                },
            }
            for spec in specs
        ]
        self._transport = transport
        base = httpx.URL(config.base_url)
        self._endpoint = base.copy_with(
            path=f"{base.path.rstrip('/')}/chat/completions"
        )
        self._messages: list[dict[str, Any]] = []
        if config.system_prompt:
            self._messages.append(
                {"role": "system", "content": config.system_prompt}
            )

    async def respond(self, message: str) -> JsonValue:
        """Send one user turn, drive any tool-calling loop, and return sanitized output."""
        saved_len = len(self._messages)
        self._messages.append({"role": "user", "content": message})
        try:
            if not self._tools or self._config.max_tool_rounds == 0:
                raw_content, cleaned_content, _ = await self._complete(
                    include_tools=False
                )
                return self._finish_turn(raw_content, cleaned_content)

            for _ in range(self._config.max_tool_rounds):
                raw_content, cleaned_content, tool_calls = await self._complete(
                    include_tools=True
                )
                if tool_calls:
                    await self._execute_tool_calls(cleaned_content, tool_calls)
                    continue
                return self._finish_turn(raw_content, cleaned_content)

            # Max tool rounds reached: force one tool-free wrap-up completion.
            raw_content, cleaned_content, _ = await self._complete(include_tools=False)
            if not cleaned_content or not cleaned_content.strip():
                raise RuntimeError(
                    "Model did not return a final response after exhausting tool rounds."
                )
            return self._finish_turn(raw_content, cleaned_content)
        except BaseException:
            del self._messages[saved_len:]
            raise

    def _finish_turn(self, raw_content: Any, cleaned_content: str | None) -> JsonValue:
        if raw_content is None:
            raise ValueError("OpenAI target returned an empty assistant message.")
        assert cleaned_content is not None
        self._messages.append({"role": "assistant", "content": cleaned_content})
        return self._format_output(cleaned_content)

    def _format_output(self, cleaned_content: str) -> JsonValue:
        if self._config.response_format == "json_object":
            return _parse_json_object_output(cleaned_content, self._api_key)
        return _sanitize_text(cleaned_content, self._api_key)

    async def _complete(
        self, *, include_tools: bool
    ) -> tuple[Any, str | None, list[Any]]:
        headers = (
            {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        )
        payload: dict[str, Any] = {
            "model": self._config.model,
            "messages": self._messages,
            "temperature": self._config.temperature,
            "max_tokens": self._config.max_tokens,
        }
        if self._config.response_format == "json_object":
            payload["response_format"] = {"type": "json_object"}
        if include_tools and self._tool_schemas:
            payload["tools"] = self._tool_schemas

        remaining = current_remaining_timeout()
        timeout = min(
            (t for t in (self._config.timeout_s, remaining) if t is not None),
            default=_DEFAULT_TIMEOUT_S,
        )

        try:
            async with httpx.AsyncClient(
                transport=self._transport, timeout=timeout
            ) as client:
                async with client.stream(
                    "POST", self._endpoint, headers=headers, json=payload
                ) as response:
                    status = response.status_code
                    if status in (408, 504):
                        raise TimeoutError(
                            f"OpenAI target timed out with status {status}."
                        )
                    if status in (429, 500, 502, 503):
                        raise TransientAgentError(
                            f"OpenAI target returned transient status {status}."
                        )
                    if status < 200 or status >= 300:
                        raise ValueError(
                            f"OpenAI target returned status {status}."
                        )
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                            raise ValueError("Oversized OpenAI response.")
                        body.extend(chunk)
        except httpx.TimeoutException as exc:
            raise TimeoutError("OpenAI target request timed out.") from exc
        except httpx.TransportError as exc:
            raise TransientAgentError("OpenAI target transport failed.") from exc
        except httpx.DecodingError as exc:
            raise ValueError("OpenAI target returned an undecodable response.") from exc

        try:
            decoded = json.loads(bytes(body), parse_constant=_nonfinite)
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise ValueError("OpenAI target returned an invalid JSON response.") from exc
        if not isinstance(decoded, dict):
            raise ValueError("OpenAI target response must be a JSON object.")

        usage = decoded.get("usage")
        if isinstance(usage, dict):
            prompt_tokens = _valid_token_count(usage.get("prompt_tokens"))
            completion_tokens = _valid_token_count(usage.get("completion_tokens"))
            if prompt_tokens is not None or completion_tokens is not None:
                record_usage(
                    input_tokens=prompt_tokens or 0,
                    output_tokens=completion_tokens or 0,
                    source="reported",
                )

        choices = decoded.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ValueError("OpenAI target response did not include any choices.")
        choice = choices[0]
        if not isinstance(choice, dict) or not isinstance(choice.get("message"), dict):
            raise ValueError("OpenAI target choice did not include a valid message.")
        message = choice["message"]

        raw_content = message.get("content")
        cleaned_content = _extract_content_text(raw_content)
        raw_tool_calls = message.get("tool_calls")
        if raw_tool_calls is None:
            tool_calls: list[Any] = []
        elif isinstance(raw_tool_calls, list):
            tool_calls = raw_tool_calls
        else:
            raise ValueError("OpenAI target tool_calls must be a list.")
        return raw_content, cleaned_content, tool_calls

    async def _execute_tool_calls(
        self, cleaned_content: str | None, tool_calls: list[Any]
    ) -> None:
        normalized: list[tuple[str, str, Any, str]] = []
        history_calls: list[dict[str, Any]] = []
        for idx, call in enumerate(tool_calls):
            if not isinstance(call, dict):
                call_id = f"call_{idx}"
                name = "<invalid>"
                raw_args: Any = ""
                args_text = ""
            else:
                raw_id = call.get("id")
                call_id = raw_id if isinstance(raw_id, str) and raw_id else f"call_{idx}"
                func = call.get("function")
                if isinstance(func, dict):
                    raw_name = func.get("name")
                    name = (
                        raw_name
                        if isinstance(raw_name, str) and raw_name
                        else "<unknown>"
                    )
                    raw_args = func.get("arguments", "{}")
                else:
                    name = "<unknown>"
                    raw_args = ""
                args_text = (
                    raw_args
                    if isinstance(raw_args, str)
                    else json.dumps(_to_json_safe(raw_args), ensure_ascii=False)
                )
            normalized.append((call_id, name, raw_args, args_text))
            history_calls.append(
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": args_text},
                }
            )

        self._messages.append(
            {
                "role": "assistant",
                "content": cleaned_content if cleaned_content else None,
                "tool_calls": history_calls,
            }
        )

        for call_id, name, raw_args, _ in normalized:
            parsed_args, parse_error = _parse_tool_arguments(raw_args)
            safe_name = _sanitize_text(name, self._api_key)
            actor = "agent"
            duration_ms = 0.0
            safe_args: dict[str, JsonValue] = {}
            safe_result: JsonValue = None
            error_msg: str | None = None

            if parse_error is not None:
                error_msg = _sanitize_text(parse_error, self._api_key)
            else:
                assert parsed_args is not None
                sanitized_args = _sanitize_json(
                    _to_json_safe(parsed_args), self._api_key
                )
                safe_args = (
                    sanitized_args if isinstance(sanitized_args, dict) else {}
                )
                spec = self._tools_by_name.get(name)
                if spec is None:
                    error_msg = _sanitize_text(
                        f"Unknown tool '{safe_name}'.", self._api_key
                    )
                else:
                    actor = spec.actor
                    safe_name = spec.name
                    started = perf_counter()
                    try:
                        outcome = spec.handler(**parsed_args)
                        raw_result = (
                            await outcome if inspect.isawaitable(outcome) else outcome
                        )
                    except Exception as exc:
                        error_msg = _sanitize_text(
                            f"{type(exc).__name__}: {exc}", self._api_key
                        )
                    else:
                        safe_result = _sanitize_json(
                            _to_json_safe(raw_result), self._api_key
                        )
                    duration_ms = (perf_counter() - started) * 1000

            record_tool(
                safe_name,
                safe_args,
                safe_result,
                actor=actor,
                duration_ms=duration_ms,
                error=error_msg,
            )
            tool_payload = (
                {"error": error_msg} if error_msg is not None else safe_result
            )
            self._messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(tool_payload, ensure_ascii=False),
                }
            )


def _parse_tool_arguments(
    raw_args: Any,
) -> tuple[dict[str, Any] | None, str | None]:
    if isinstance(raw_args, dict):
        return raw_args, None
    if not isinstance(raw_args, str):
        return None, "Tool arguments must be a JSON object string."
    try:
        parsed = json.loads(raw_args, parse_constant=_nonfinite)
    except (ValueError, RecursionError) as exc:
        return None, f"Invalid JSON tool arguments: {exc}"
    if not isinstance(parsed, dict):
        return None, "Tool arguments must decode to a JSON object."
    return parsed, None


def build_openai_factory(
    config: OpenAIChatTargetConfig,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Callable[[], OpenAIChatSession]:
    """Validate required env vars and toolset, returning a per-case session factory."""
    api_key = _resolve_api_key(config)
    tool_factory = _resolve_tool_factory(config)

    def factory() -> OpenAIChatSession:
        return OpenAIChatSession(
            config,
            api_key=api_key,
            tool_factory=tool_factory,
            transport=transport,
        )

    return factory
