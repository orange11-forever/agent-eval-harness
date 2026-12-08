"""Public trace callbacks for agent adapters and tools, scoped to one attempt."""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from time import perf_counter
from typing import Literal

from pydantic import JsonValue

from backend.app.models.trace import ToolCallRecord, TrajectoryStep


TokenSource = Literal["reported", "estimated"]
StepKind = Literal["prompt", "decision", "tool", "response", "error"]

_REDACTED = "[redacted]"
_PRIVATE_FIELDS = {
    "analysis",
    "analysiscontent",
    "chainofthought",
    "hiddenreasoning",
    "privateanalysis",
    "privatechainofthought",
    "privatereasoning",
    "scratchpad",
    "thinking",
    "thought",
    "thoughts",
}
_SECRET_FIELD = re.compile(
    r"(?:apikey|authorization|auth|bearer|cookie|credential|password|passwd|passphrase|privatekey|secret|token)s?$"
)
_THINK_BLOCK = re.compile(
    r"<(think(?:ing)?|analysis|reasoning|scratchpad)\b[^>]*>.*?(?:</\1\s*>|\Z)",
    re.I | re.S,
)
_KEYED_SECRET = re.compile(
    r"""(?ix)(\b(?:api[\s_-]?key|(?:\w+[_-])?token|client[\s_-]?secret|password|passwd|passphrase|
        authorization|credentials?|cookie|secret)\b["']?\s*(?:[:=]\s*|\bis\s+))
        (?:"[^"]*"|'[^']*'|(?:bearer|basic)\s+[^\s,;]+|[^\s,;&]+)"""
)
_BLOCK_TYPES = {
    "analysis",
    "reasoning",
    "reasoning_content",
    "reasoning_text",
    "redacted_thinking",
    "thinking",
}
_TOKEN_TEXT = re.compile(
    r"\b(?:Bearer\s+[A-Za-z0-9._~+/\-=]+|sk-[a-z0-9_-]{12,}|gh[pousr]_[a-z0-9]{12,}|"
    r"github_pat_[a-z0-9_]{12,}|xox[baprs]-[a-z0-9-]{12,})",
    re.I,
)


class _DuplicateField(ValueError):
    pass


def _unique_fields(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise _DuplicateField
    return fields


def _public_text(text: str, sensitive_literal: str = "") -> str:
    if text.lstrip().startswith(("{", "[")):
        try:
            decoded = json.loads(text, object_pairs_hook=_unique_fields)
        except _DuplicateField:
            return "[ambiguous JSON]"
        except ValueError:
            pass
        except RecursionError:
            return "[unreadable JSON]"
        else:
            # Preserve the adapter's string type while sanitizing serialized provider envelopes.
            public = _export(decoded, sensitive_literal, opaque_objects=False)
            return text if public == decoded else json.dumps(public, ensure_ascii=False)
    text = _THINK_BLOCK.sub("", text)
    text = _KEYED_SECRET.sub(lambda match: match[1] + _REDACTED, text)
    text = _TOKEN_TEXT.sub(_REDACTED, text)
    return text.replace(sensitive_literal, _REDACTED) if sensitive_literal else text


def _export(
    value: object, sensitive_literal: str, *, opaque_objects: bool
) -> JsonValue:
    if isinstance(value, str):
        return _public_text(value, sensitive_literal)
    if isinstance(value, dict):
        block_type = value.get("type")
        if (isinstance(block_type, str) and block_type in _BLOCK_TYPES) or value.get(
            "channel"
        ) == "analysis":
            return None
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("Public JSON objects require string keys.")
            normalized = re.sub(r"[^a-z0-9]", "", key.lower())
            if normalized in _PRIVATE_FIELDS or normalized.startswith("reasoning"):
                continue
            exported_key = _public_text(key, sensitive_literal)
            if _SECRET_FIELD.search(normalized) and normalized not in {
                "inputtokens",
                "outputtokens",
            }:
                result[exported_key] = _REDACTED
            else:
                result[exported_key] = _export(
                    item, sensitive_literal, opaque_objects=opaque_objects
                )
        return result
    if isinstance(value, list) or (opaque_objects and isinstance(value, tuple)):
        return [
            _export(item, sensitive_literal, opaque_objects=opaque_objects)
            for item in value
        ]
    if value is None or isinstance(value, (int, bool)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if opaque_objects:
        return "[non-JSON value]"
    raise TypeError("An agent response must be finite JSON.")


def public_value(value: JsonValue, *, sensitive_literal: str = "") -> JsonValue:
    """Copy public JSON for export; optionally mask a known credential wherever it occurs."""
    return _export(value, sensitive_literal, opaque_objects=False)


def _tool_value(value: object) -> JsonValue:
    # An SDK handle or arbitrary object's repr can expose a complete provider request.
    try:
        return _export(value, "", opaque_objects=True)
    except (TypeError, RecursionError):
        return "[non-JSON value]"


@dataclass
class _Usage:
    input_tokens: int
    output_tokens: int
    source: TokenSource


class AttemptTrace:
    def __init__(
        self,
        attempt: int,
        case_started_at: float,
        first_index: int,
        evaluation_id: str,
        *,
        deadline: float | None = None,
    ):
        self.attempt = attempt
        self.case_started_at = case_started_at
        self.first_index = first_index
        self.evaluation_id = evaluation_id
        self.deadline = deadline
        self.steps: list[TrajectoryStep] = []
        self.active = False
        self.last_turn: int | None = None
        self.pending_usage: dict[tuple[int | None, str], _Usage] = {}
        self.open_tools: dict[int, TrajectoryStep] = {}

    def elapsed_ms(self) -> float:
        return (perf_counter() - self.case_started_at) * 1000

    def append(
        self,
        kind: StepKind,
        actor: str,
        content: str = "",
        *,
        turn: int | None = None,
        content_format: Literal["text", "json"] = "text",
        duration_ms: float = 0,
        tool: ToolCallRecord | None = None,
        usage: _Usage | None = None,
    ) -> TrajectoryStep:
        if turn is None and _current.get() is self:
            turn = _turn.get()
        step = TrajectoryStep(
            index=self.first_index + len(self.steps),
            kind=kind,
            actor=_public_text(actor),
            content=content,
            content_format=content_format,
            turn=turn,
            elapsed_ms=self.elapsed_ms(),
            duration_ms=duration_ms,
            attempt=self.attempt,
            tool=tool,
            input_tokens=usage.input_tokens if usage else 0,
            output_tokens=usage.output_tokens if usage else 0,
            token_source=usage.source if usage else "none",
        )
        self.steps.append(step)
        return step

    def flush_usage(self, key: tuple[int | None, str]) -> None:
        turn, actor = key
        self.append(
            "decision",
            actor,
            "Model usage",
            turn=turn,
            usage=self.pending_usage.pop(key),
        )

    @contextmanager
    def capture(self) -> Iterator[None]:
        token = _current.set(self)
        turn_token = _turn.set(None)
        self.active = True
        try:
            yield
        finally:
            self.active = False
            _turn.reset(turn_token)
            _current.reset(token)
            # Child tasks inherit ContextVars. Seal unfinished calls when their session exits.
            for step in self.open_tools.values():
                step.duration_ms = self.elapsed_ms() - step.elapsed_ms
                step.tool.error = "Tool was still running when the agent session ended."
            self.open_tools.clear()
            for key in list(self.pending_usage):
                self.flush_usage(key)


_current: ContextVar[AttemptTrace | None] = ContextVar(
    "public_agent_trace", default=None
)
_turn: ContextVar[int | None] = ContextVar("public_agent_turn", default=None)


def _active() -> AttemptTrace | None:
    trace = _current.get()
    return trace if trace and trace.active else None


def current_evaluation_id() -> str | None:
    """Opaque per-evaluation UUID, stable on retries, for adapter-side idempotency keys."""
    trace = _active()
    return trace.evaluation_id if trace is not None else None


def current_remaining_timeout() -> float | None:
    """Remaining seconds in the active attempt's timeout budget, or None if unavailable."""
    trace = _active()
    if trace is None or trace.deadline is None:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    remaining = trace.deadline - loop.time()
    return max(0.001, remaining)


@contextmanager
def user_turn(number: int) -> Iterator[None]:
    """Associate all work launched by this turn with its original user message."""
    trace = _active()
    token = _turn.set(number)
    if trace is not None:
        trace.last_turn = number
    try:
        yield
    finally:
        _turn.reset(token)


def record_prompt(message: str, *, actor: str = "user") -> None:
    if trace := _active():
        trace.append("prompt", actor, _public_text(message))


def record_decision(summary: str, *, actor: str = "agent") -> None:
    """Record a public action summary supplied by the adapter."""
    if trace := _active():
        trace.append("decision", actor, _public_text(summary))


def record_usage(
    *,
    input_tokens: int,
    output_tokens: int,
    source: TokenSource = "reported",
    actor: str = "agent",
) -> None:
    """Count each model call once. Usage attaches to the actor's next public reply."""
    trace = _active()
    if trace is None:
        return
    if any(type(n) is not int or n < 0 for n in (input_tokens, output_tokens)):
        raise ValueError("Token counts must be nonnegative integers.")
    if source not in ("reported", "estimated"):
        raise ValueError("Unknown token source.")
    key = (_turn.get(), actor)
    pending = trace.pending_usage.get(key)
    if pending and pending.source == source:
        pending.input_tokens += input_tokens
        pending.output_tokens += output_tokens
    else:
        if pending:
            trace.flush_usage(key)
        trace.pending_usage[key] = _Usage(input_tokens, output_tokens, source)


def record_response(
    output: JsonValue, *, actor: str = "agent", duration_ms: float = 0
) -> JsonValue:
    exported = public_value(output)
    if trace := _active():
        text = (
            exported
            if isinstance(exported, str)
            else json.dumps(exported, ensure_ascii=False)
        )
        trace.append(
            "response",
            actor,
            text,
            content_format="text" if isinstance(exported, str) else "json",
            duration_ms=duration_ms,
            usage=trace.pending_usage.pop((_turn.get(), actor), None),
        )
    return exported


def record_tool(
    name: str,
    arguments: dict[str, JsonValue],
    result: JsonValue = None,
    *,
    actor: str = "agent",
    duration_ms: float = 0,
    error: str | None = None,
) -> None:
    """Callback for runtimes that already report completed tool events."""
    if trace := _active():
        call = ToolCallRecord(
            name=_public_text(name),
            arguments=public_value(arguments),
            result=_tool_value(result),
            error=_public_text(error) if error is not None else None,
        )
        trace.append("tool", actor, duration_ms=duration_ms, tool=call)


@contextmanager
def _tool_span(name, actor, signature, args, kwargs):
    trace = _active()
    if trace is None:
        yield lambda value: value
        return
    try:
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        fields = {k: v for k, v in bound.arguments.items() if k not in {"self", "cls"}}
    except TypeError:
        fields = {}
    # Redact by parameter name before inspecting values, including bound method arguments.
    exported = _tool_value(fields)
    call = ToolCallRecord(
        name=_public_text(name),
        arguments=exported if isinstance(exported, dict) else {},
    )
    step = trace.append("tool", actor, tool=call)
    trace.open_tools[step.index] = step

    def completed(value):
        if trace.active:
            call.result = _tool_value(value)
        return value

    try:
        yield completed
    except BaseException as exc:
        if trace.active:
            call.error = type(exc).__name__
        raise
    finally:
        if trace.active:
            step.duration_ms = trace.elapsed_ms() - step.elapsed_ms
            trace.open_tools.pop(step.index, None)


def trace_tool(
    func: Callable | None = None, *, name: str | None = None, actor: str = "agent"
):
    """Use @trace_tool or @trace_tool(name="lookup", actor="researcher") on sync or async tools."""

    def decorate(fn):
        tool_name = name or fn.__name__
        signature = inspect.signature(fn)
        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def async_call(*args, **kwargs):
                with _tool_span(tool_name, actor, signature, args, kwargs) as completed:
                    return completed(await fn(*args, **kwargs))

            return async_call

        @wraps(fn)
        def sync_call(*args, **kwargs):
            with _tool_span(tool_name, actor, signature, args, kwargs) as completed:
                return completed(fn(*args, **kwargs))

        return sync_call

    return decorate(func) if func is not None else decorate
