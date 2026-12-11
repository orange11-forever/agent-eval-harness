"""HTTP remote agent adapter with bounded streaming, trace ingestion, and secret redaction."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from typing import Literal, cast
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from backend.app.core.runner import TransientAgentError
from backend.app.core.tracer import (
    TokenSource,
    current_evaluation_id,
    current_remaining_timeout,
    public_value,
    record_decision,
    record_tool,
    record_usage,
)
from backend.app.models.trace import Contract


_ENV_PREFIX = "env:"
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\Z")
_SECRET_HEADER_RE = re.compile(
    r"(?:apikey|authorization|auth|bearer|cookie|credential|password|passwd|passphrase|privatekey|secret|token)s?$"
)
_AUTH_SCHEME_RE = re.compile(r"^(?:bearer|basic)\s+(.+)$", re.I)
_MAX_RESPONSE_BYTES = 512 * 1024
_DEFAULT_TIMEOUT_S = 30.0


class HttpTargetConfig(Contract):
    """Operator-supplied configuration for a remote HTTP agent endpoint."""

    type: Literal["http"] = "http"
    title: str | None = None
    description: str = ""
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    timeout_s: float | None = Field(default=None, gt=0, le=600)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        try:
            parsed = httpx.URL(value)
        except httpx.InvalidURL as exc:
            raise ValueError("HTTP target url is invalid.") from exc
        if parsed.scheme not in ("http", "https") or not parsed.host or parsed.userinfo:
            raise ValueError(
                "HTTP target url must use http or https with a host and no userinfo."
            )
        return value

    @field_validator("headers")
    @classmethod
    def validate_headers(cls, value: dict[str, str]) -> dict[str, str]:
        for name, header_value in value.items():
            if header_value.startswith(_ENV_PREFIX):
                env_name = header_value[len(_ENV_PREFIX) :]
                if not _ENV_NAME_RE.match(env_name):
                    raise ValueError(
                        f"Header '{name}' references an invalid environment variable name."
                    )
        return value


class _DecisionPayload(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    summary: str
    actor: str = "agent"


class _ToolCallPayload(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    name: str = Field(min_length=1)
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    result: JsonValue = None
    error: str | None = None
    actor: str = "agent"
    duration_ms: float = Field(default=0, ge=0)


class _UsagePayload(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    source: TokenSource = "reported"


class _HttpResponseEnvelope(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    output: JsonValue
    decisions: list[str | _DecisionPayload] = Field(default_factory=list)
    tool_calls: list[_ToolCallPayload] = Field(default_factory=list)
    usage: _UsagePayload | None = None


def _nonfinite(_: str) -> None:
    raise ValueError("Nonfinite JSON number")


def _is_secret_header(name: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    return bool(_SECRET_HEADER_RE.search(normalized))


def missing_http_env_vars(config: HttpTargetConfig) -> list[str]:
    """Return sorted unique unset or blank environment variable names referenced by headers."""
    missing: set[str] = set()
    for value in config.headers.values():
        if value.startswith(_ENV_PREFIX):
            env_name = value[len(_ENV_PREFIX) :]
            if not os.getenv(env_name, "").strip():
                missing.add(env_name)
    return sorted(missing)


def _resolve_headers(
    config: HttpTargetConfig,
) -> tuple[dict[str, str], tuple[str, ...]]:
    missing = missing_http_env_vars(config)
    if missing:
        raise ValueError(
            f"Missing required environment variable(s) for HTTP target: {', '.join(missing)}."
        )
    resolved: dict[str, str] = {}
    secrets: set[str] = set()
    for name, raw_value in config.headers.items():
        if raw_value.startswith(_ENV_PREFIX):
            env_name = raw_value[len(_ENV_PREFIX) :]
            header_value = os.getenv(env_name, "").strip()
            is_secret = True
        else:
            header_value = raw_value
            is_secret = _is_secret_header(name)
        resolved[name] = header_value
        if is_secret and header_value:
            secrets.add(header_value)
            match = _AUTH_SCHEME_RE.match(header_value)
            if match and match.group(1).strip():
                secrets.add(match.group(1).strip())
    ordered_secrets = tuple(sorted(secrets, key=len, reverse=True))
    return resolved, ordered_secrets


def _sanitize_json(value: JsonValue, sensitive_literals: tuple[str, ...]) -> JsonValue:
    if not sensitive_literals:
        return public_value(value)
    result = value
    for literal in sensitive_literals:
        result = public_value(result, sensitive_literal=literal)
    return result


def _sanitize_text(text: str, sensitive_literals: tuple[str, ...]) -> str:
    return cast(str, _sanitize_json(text, sensitive_literals))


class HttpAgentSession:
    """Per-evaluation stateful HTTP session conforming to AgentSession."""

    def __init__(
        self,
        config: HttpTargetConfig,
        *,
        headers: dict[str, str] | None = None,
        sensitive_literals: tuple[str, ...] = (),
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if headers is None:
            resolved_headers, resolved_literals = _resolve_headers(config)
        else:
            resolved_headers = dict(headers)
            resolved_literals = sensitive_literals
        self._config = config
        self._headers = resolved_headers
        self._sensitive_literals = resolved_literals
        self._transport = transport
        # Retries replay the same remote conversation with the same turn keys.
        self.session_id = current_evaluation_id() or str(uuid4())
        self.turn = 0

    async def respond(self, message: str) -> JsonValue:
        """Send one user turn to the remote HTTP agent and record public trace artifacts."""
        self.turn += 1
        evaluation_id = current_evaluation_id()
        payload: dict[str, JsonValue] = {
            "evaluation_id": evaluation_id,
            "session_id": self.session_id,
            "turn": self.turn,
            "message": message,
        }
        headers = dict(self._headers)
        if evaluation_id is not None:
            headers["X-Idempotency-Key"] = f"{evaluation_id}:{self.turn}"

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
                    "POST", self._config.url, headers=headers, json=payload
                ) as response:
                    status = response.status_code
                    if status in (408, 504):
                        raise TimeoutError(
                            f"HTTP agent timed out with status {status}."
                        )
                    if status in (429, 500, 502, 503):
                        raise TransientAgentError(
                            f"HTTP agent returned transient status {status}."
                        )
                    if status < 200 or status >= 300:
                        raise ValueError(f"HTTP agent returned status {status}.")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                            raise ValueError("Oversized HTTP agent response.")
                        body.extend(chunk)
        except httpx.TimeoutException as exc:
            raise TimeoutError("HTTP agent request timed out.") from exc
        except httpx.TransportError as exc:
            raise TransientAgentError("HTTP agent transport failed.") from exc
        except httpx.DecodingError as exc:
            raise ValueError("HTTP agent returned an undecodable response.") from exc

        try:
            decoded = json.loads(bytes(body), parse_constant=_nonfinite)
            if not isinstance(decoded, dict):
                raise ValueError("HTTP agent response must be a JSON object.")
            envelope = _HttpResponseEnvelope.model_validate(decoded)
        except (UnicodeDecodeError, ValueError, TypeError, RecursionError) as exc:
            raise ValueError("HTTP agent returned an invalid JSON response.") from exc

        self._record_trace(envelope)
        return _sanitize_json(envelope.output, self._sensitive_literals)

    def _record_trace(self, envelope: _HttpResponseEnvelope) -> None:
        for decision in envelope.decisions:
            if isinstance(decision, str):
                summary = _sanitize_text(decision, self._sensitive_literals)
                if summary:
                    record_decision(summary)
            else:
                summary = _sanitize_text(decision.summary, self._sensitive_literals)
                actor = _sanitize_text(decision.actor, self._sensitive_literals) or "agent"
                if summary:
                    record_decision(summary, actor=actor)

        for call in envelope.tool_calls:
            name = _sanitize_text(call.name, self._sensitive_literals)
            arguments = _sanitize_json(call.arguments, self._sensitive_literals)
            if not isinstance(arguments, dict):
                arguments = {}
            result = _sanitize_json(call.result, self._sensitive_literals)
            error = (
                _sanitize_text(call.error, self._sensitive_literals)
                if call.error is not None
                else None
            )
            actor = _sanitize_text(call.actor, self._sensitive_literals) or "agent"
            record_tool(
                name,
                arguments,
                result,
                actor=actor,
                duration_ms=call.duration_ms,
                error=error,
            )

        if envelope.usage is not None:
            record_usage(
                input_tokens=envelope.usage.input_tokens,
                output_tokens=envelope.usage.output_tokens,
                source=envelope.usage.source,
            )


def build_http_factory(
    config: HttpTargetConfig,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Callable[[], HttpAgentSession]:
    """Validate referenced environment variables and return a session factory."""
    headers, sensitive_literals = _resolve_headers(config)

    def factory() -> HttpAgentSession:
        return HttpAgentSession(
            config,
            headers=headers,
            sensitive_literals=sensitive_literals,
            transport=transport,
        )

    return factory
