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
from functools import partial, wraps
from threading import RLock
from time import perf_counter
from types import FunctionType, MethodType
from typing import Literal, ParamSpec, TypeVar, cast

from pydantic import JsonValue

from backend.app.models.trace import ToolCallRecord, TrajectoryStep


TokenSource = Literal["reported", "estimated"]
StepKind = Literal["prompt", "decision", "tool", "response", "error"]
_P = ParamSpec("_P")
_T = TypeVar("_T")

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
_TOKEN_COUNTS = {
    "acceptedpredictiontokens", "audiotokens", "cachedtokens", "completiontokens", "inputtokens",
    "maxcompletiontokens", "maxinputtokens", "maxoutputtokens", "maxtokens", "mintokens",
    "outputtokens", "prompttokens", "reasoningtokens", "rejectedpredictiontokens",
    "remainingtokens", "totaltokens", "usedtokens",
}
_PAGINATION_TOKENS = {
    "continuationtoken", "nextpagetoken", "nexttoken", "pagetoken", "paginationtoken",
    "previouspagetoken", "prevpagetoken",
}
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


def _public_text(
    text: str, sensitive_literal: str = "", *, preserve_pagination_tokens: bool = False
) -> str:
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
            public = _export(
                decoded, sensitive_literal, opaque_objects=False,
                preserve_pagination_tokens=preserve_pagination_tokens,
            )
            return text if public == decoded else json.dumps(public, ensure_ascii=False)
    text = _THINK_BLOCK.sub("", text)
    text = _KEYED_SECRET.sub(lambda match: match[1] + _REDACTED, text)
    text = _TOKEN_TEXT.sub(_REDACTED, text)
    literals = _trace_literals.get()
    if sensitive_literal and sensitive_literal not in literals:
        literals = (sensitive_literal, *literals)
    for literal in literals:
        text = text.replace(literal, _REDACTED)
    return text


def _export(
    value: object, sensitive_literal: str, *, opaque_objects: bool,
    preserve_pagination_tokens: bool = False,
) -> JsonValue:
    if isinstance(value, str):
        return _public_text(
            value, sensitive_literal, preserve_pagination_tokens=preserve_pagination_tokens
        )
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
            is_count = normalized in _TOKEN_COUNTS and type(item) in (int, float)
            if not is_count and (normalized in _PRIVATE_FIELDS or normalized.startswith("reasoning")):
                continue
            exported_key = _public_text(key, sensitive_literal)
            is_cursor = preserve_pagination_tokens and normalized in _PAGINATION_TOKENS
            if _SECRET_FIELD.search(normalized) and not (is_count or is_cursor):
                result[exported_key] = _REDACTED
            else:
                result[exported_key] = _export(
                    item, sensitive_literal, opaque_objects=opaque_objects,
                    preserve_pagination_tokens=preserve_pagination_tokens,
                )
        return result
    if isinstance(value, list) or (opaque_objects and isinstance(value, tuple)):
        return [
            _export(
                item, sensitive_literal, opaque_objects=opaque_objects,
                preserve_pagination_tokens=preserve_pagination_tokens,
            )
            for item in value
        ]
    if value is None or isinstance(value, (int, bool)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if opaque_objects:
        return "[non-JSON value]"
    raise TypeError("An agent response must be finite JSON.")


def public_value(
    value: JsonValue, *, sensitive_literal: str = "", preserve_pagination_tokens: bool = False
) -> JsonValue:
    """Copy public JSON for export; optionally mask a known credential wherever it occurs."""
    return _export(
        value, sensitive_literal, opaque_objects=False,
        preserve_pagination_tokens=preserve_pagination_tokens,
    )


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
        self.lock = RLock()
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
        span_start: bool = False,
        completed_at: float | None = None,
        tool: ToolCallRecord | None = None,
        usage: _Usage | None = None,
    ) -> TrajectoryStep:
        if turn is None and _current.get() is self:
            turn = _turn.get()
        with self.lock:
            elapsed_ms = self.elapsed_ms()
            started_ms = None
            if span_start:
                started_ms = elapsed_ms
            elif duration_ms:
                completed_ms = (
                    elapsed_ms if completed_at is None else (completed_at - self.case_started_at) * 1000
                )
                started_ms = max(0, completed_ms - duration_ms)
            step = TrajectoryStep(
                index=self.first_index + len(self.steps),
                kind=kind,
                actor=_public_text(actor),
                content=content,
                content_format=content_format,
                turn=turn,
                elapsed_ms=elapsed_ms,
                started_ms=started_ms,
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
        with self.lock:
            self.active = True
        try:
            yield
        finally:
            _turn.reset(turn_token)
            _current.reset(token)
            with self.lock:
                self.active = False
                # Seal unfinished calls and prevent late callbacks from rewriting the trace.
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
_trace_literals: ContextVar[tuple[str, ...]] = ContextVar("public_trace_literals", default=())
_suppressed_tools: ContextVar[frozenset[int]] = ContextVar(
    "suppressed_public_tools", default=frozenset()
)


def _active() -> AttemptTrace | None:
    trace = _current.get()
    return trace if trace and trace.active else None


@contextmanager
def _trace_event() -> Iterator[AttemptTrace | None]:
    trace = _current.get()
    if trace is None:
        yield None
        return
    with trace.lock:
        yield trace if trace.active else None


def bind_trace_context(callback: Callable[_P, _T]) -> Callable[_P, _T]:
    """Bind a synchronous executor or SDK callback to the current attempt and user turn."""
    trace, turn = _active(), _turn.get()
    literals = _trace_literals.get()

    @wraps(callback)
    def bound(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        trace_token = _current.set(trace)
        turn_token = _turn.set(turn)
        literal_token = _trace_literals.set(literals)
        try:
            return callback(*args, **kwargs)
        finally:
            _trace_literals.reset(literal_token)
            _turn.reset(turn_token)
            _current.reset(trace_token)

    return bound


@contextmanager
def mask_trace_literal(literal: str) -> Iterator[None]:
    """Redact a known credential from this operation's public callbacks and nested tools."""
    literals = _trace_literals.get()
    if not literal or literal in literals:
        yield
        return
    token = _trace_literals.set((literal, *literals))
    try:
        yield
    finally:
        _trace_literals.reset(token)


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
    with _trace_event() as trace:
        if trace is not None:
            trace.append("prompt", actor, _public_text(message))


def record_decision(summary: str, *, actor: str = "agent") -> None:
    """Record a public action summary supplied by the adapter."""
    with _trace_event() as trace:
        if trace is not None:
            trace.append("decision", actor, _public_text(summary))


def record_usage(
    *,
    input_tokens: int,
    output_tokens: int,
    source: TokenSource = "reported",
    actor: str = "agent",
) -> None:
    """Count each model call once. Usage attaches to the actor's next public reply."""
    with _trace_event() as trace:
        if trace is None:
            return
        if any(type(n) is not int or n < 0 for n in (input_tokens, output_tokens)):
            raise ValueError("Token counts must be nonnegative integers.")
        if source not in ("reported", "estimated"):
            raise ValueError("Unknown token source.")
        key = (_turn.get(), _public_text(actor))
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
    completed_at = perf_counter()
    exported = public_value(output)
    with _trace_event() as trace:
        if trace is not None:
            text = exported if isinstance(exported, str) else json.dumps(exported, ensure_ascii=False)
            trace.append(
                "response",
                actor,
                text,
                content_format="text" if isinstance(exported, str) else "json",
                duration_ms=duration_ms,
                completed_at=completed_at,
                usage=trace.pending_usage.pop((_turn.get(), _public_text(actor)), None),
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
    completed_at = perf_counter()
    with _trace_event() as trace:
        if trace is None:
            return
        call = ToolCallRecord(
            name=_public_text(name),
            arguments=public_value(arguments),
            result=_tool_value(result),
            error=_public_text(error) if error is not None else None,
        )
        trace.append("tool", actor, duration_ms=duration_ms, completed_at=completed_at, tool=call)


@contextmanager
def _tool_span(name, actor, signature, args, kwargs):
    with _trace_event() as trace:
        if trace is not None:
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
            step = trace.append("tool", actor, span_start=True, tool=call)
            trace.open_tools[step.index] = step
    if trace is None:
        yield lambda value: value
        return

    def finish():
        step.duration_ms = trace.elapsed_ms() - step.elapsed_ms
        trace.open_tools.pop(step.index, None)

    def completed(value):
        with trace.lock:
            if trace.active:
                call.result = _tool_value(value)
                finish()
        return value

    try:
        yield completed
    except BaseException as exc:
        with trace.lock:
            if trace.active:
                call.error = _public_text(type(exc).__name__)
                finish()
        raise


def _traced_original(target):
    if not isinstance(target, FunctionType):
        return None
    marker = target.__dict__.get("_trace_tool_wrapper")
    # functools.wraps may copy the marker to an ordinary wrapper.
    if isinstance(marker, tuple) and len(marker) == 2 and marker[0] is target:
        return marker[1]
    return None


def unwrap_traced_tool(handler: Callable[_P, _T]) -> Callable[_P, _T]:
    """Remove a directly applied trace_tool wrapper while keeping any bound receiver."""
    target = handler.__func__ if isinstance(handler, MethodType) else handler
    original = _traced_original(target)
    if original is None:
        return handler
    if isinstance(handler, MethodType):
        original = MethodType(original, handler.__self__)
    return cast(Callable[_P, _T], original)


def _wrapped_target(target):
    if isinstance(target, partial):
        return partial.func.__get__(target)
    if isinstance(target, MethodType):
        return target.__func__
    wrapped = inspect.getattr_static(target, "__wrapped__", None)
    if callable(wrapped) or isinstance(target, FunctionType):
        return wrapped
    call = inspect.getattr_static(type(target), "__call__", None)
    if type(call) in (staticmethod, classmethod):
        call = call.__func__
    return call if isinstance(call, FunctionType) else None


@contextmanager
def suppress_traced_handler(handler: Callable) -> Iterator[None]:
    """Skip the handler's own trace span when its caller records the tool call."""
    target = handler
    seen = set()
    while callable(target) and id(target) not in seen:
        seen.add(id(target))
        if _traced_original(target) is not None:
            token = _suppressed_tools.set(_suppressed_tools.get() | {id(target)})
            try:
                yield
            finally:
                _suppressed_tools.reset(token)
            return
        target = _wrapped_target(target)
    yield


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
                if id(async_call) in _suppressed_tools.get():
                    return await fn(*args, **kwargs)
                with _tool_span(tool_name, actor, signature, args, kwargs) as completed:
                    return completed(await fn(*args, **kwargs))

            async_call._trace_tool_wrapper = (async_call, fn)
            return async_call

        @wraps(fn)
        def sync_call(*args, **kwargs):
            if id(sync_call) in _suppressed_tools.get():
                return fn(*args, **kwargs)
            with _tool_span(tool_name, actor, signature, args, kwargs) as completed:
                return completed(fn(*args, **kwargs))

        sync_call._trace_tool_wrapper = (sync_call, fn)
        return sync_call

    return decorate(func) if func is not None else decorate
