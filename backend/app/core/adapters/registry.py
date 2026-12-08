"""Operator-managed agent target registry and JSON configuration loader."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from pydantic import Field, JsonValue, ValidationError, field_validator

from backend.app.core.simulator import AgentSession
from backend.app.demo_agent import DemoAgent
from backend.app.models.trace import Contract, TARGET_ID_PATTERN, TargetSummary

from .http_adapter import HttpTargetConfig, build_http_factory, missing_http_env_vars
from .openai_adapter import (
    OpenAIChatTargetConfig,
    build_openai_factory,
    missing_openai_env_vars,
)
from .python_adapter import configured_factory, load_factory


_RESERVED_TARGET_IDS = frozenset({"demo", "demo-regression"})
_TARGET_ID_RE = re.compile(TARGET_ID_PATTERN.removesuffix("$") + r"\Z")


class TargetConfigError(ValueError):
    """Raised when the operator targets file is missing, invalid, or uses reserved IDs."""


class TargetNotFoundError(ValueError):
    """Raised when a requested target ID is not registered."""


class PythonTargetConfig(Contract):
    """Operator-supplied configuration for an in-process Python agent factory."""

    type: Literal["python"] = "python"
    title: str | None = None
    description: str = ""
    factory: str
    kwargs: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("factory")
    @classmethod
    def validate_factory(cls, value: str) -> str:
        module_name, separator, attribute = value.partition(":")
        if (
            not separator
            or not all(part.isidentifier() for part in module_name.split("."))
            or not attribute.isidentifier()
        ):
            raise ValueError("Python target factory must be module:factory.")
        return value


TargetConfig = Annotated[
    PythonTargetConfig | HttpTargetConfig | OpenAIChatTargetConfig,
    Field(discriminator="type"),
]


class TargetsFile(Contract):
    """Validated schema for operator-managed targets.json configuration."""

    version: Literal[1] = 1
    targets: dict[str, TargetConfig] = Field(default_factory=dict)

    @field_validator("targets")
    @classmethod
    def validate_targets(
        cls, value: dict[str, TargetConfig]
    ) -> dict[str, TargetConfig]:
        for target_id in value:
            if not _TARGET_ID_RE.fullmatch(target_id):
                raise ValueError(
                    f"Invalid target id '{target_id}': must match {TARGET_ID_PATTERN}."
                )
            if target_id in _RESERVED_TARGET_IDS:
                raise ValueError(
                    f"Target id '{target_id}' is reserved and cannot be overridden."
                )
        return value


class TargetRegistry:
    """Resolve public target summaries and runtime session factories."""

    def __init__(self, config: TargetsFile | None = None) -> None:
        self.config = config if config is not None else TargetsFile()

    def list_summaries(self) -> list[TargetSummary]:
        """Return sanitized public summaries for built-in and configured targets."""
        summaries = [
            TargetSummary(
                id="demo",
                kind="builtin",
                title="demo",
                description="内置参考实现（工具顺序完整）",
                configured=True,
            ),
            TargetSummary(
                id="demo-regression",
                kind="builtin",
                title="demo-regression",
                description="内置回归示例（跳过开单前查库）",
                configured=True,
            ),
        ]
        if "custom" not in self.config.targets:
            custom_configured = bool(os.getenv("HARNESS_AGENT_FACTORY", "").strip())
            summaries.append(
                TargetSummary(
                    id="custom",
                    kind="builtin",
                    title="custom",
                    description="自定义业务适配器（需配置 HARNESS_AGENT_FACTORY）",
                    configured=custom_configured,
                    status_hint=""
                    if custom_configured
                    else "Missing env: HARNESS_AGENT_FACTORY",
                )
            )

        for target_id, cfg in self.config.targets.items():
            summaries.append(_summarize_configured_target(target_id, cfg))

        return summaries

    def resolve_factory(self, target_id: str) -> Callable[[], AgentSession]:
        """Return a zero-argument AgentSession factory for the requested target ID."""
        if target_id == "demo":
            return cast(Callable[[], AgentSession], partial(DemoAgent, regression=False))
        if target_id == "demo-regression":
            return cast(Callable[[], AgentSession], partial(DemoAgent, regression=True))

        cfg = self.config.targets.get(target_id)
        if cfg is not None:
            if isinstance(cfg, PythonTargetConfig):
                return load_factory(cfg.factory, cfg.kwargs)
            if isinstance(cfg, HttpTargetConfig):
                return cast(Callable[[], AgentSession], build_http_factory(cfg))
            if isinstance(cfg, OpenAIChatTargetConfig):
                return cast(Callable[[], AgentSession], build_openai_factory(cfg))
            raise TargetNotFoundError(f"Unknown agent target '{target_id}'.")

        if target_id == "custom":
            return configured_factory()

        raise TargetNotFoundError(f"Unknown agent target '{target_id}'.")


def _summarize_configured_target(
    target_id: str, cfg: PythonTargetConfig | HttpTargetConfig | OpenAIChatTargetConfig
) -> TargetSummary:
    if isinstance(cfg, PythonTargetConfig):
        return TargetSummary(
            id=target_id,
            kind="python",
            title=cfg.title or target_id,
            description=cfg.description,
            configured=True,
        )
    if isinstance(cfg, HttpTargetConfig):
        missing = missing_http_env_vars(cfg)
        return TargetSummary(
            id=target_id,
            kind="http",
            title=cfg.title or target_id,
            description=cfg.description,
            configured=not missing,
            status_hint="" if not missing else f"Missing env: {', '.join(missing)}",
        )
    missing = missing_openai_env_vars(cfg)
    return TargetSummary(
        id=target_id,
        kind="openai_chat",
        title=cfg.title or target_id,
        description=cfg.description,
        model=cfg.model,
        configured=not missing,
        status_hint="" if not missing else f"Missing env: {', '.join(missing)}",
    )


def _nonfinite(_: str) -> None:
    raise ValueError("Nonfinite JSON number.")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, val in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key '{key}'.")
        result[key] = val
    return result


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors(include_url=False, include_context=False):
        loc = ".".join(str(item) for item in err.get("loc", ()))
        msg = err.get("msg", "Invalid value")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts) or "Validation failed."


def load_registry(path: str | Path | None = None) -> TargetRegistry:
    """Load and validate an operator targets JSON file into a TargetRegistry."""
    raw = path if path is not None else os.getenv("HARNESS_TARGETS_FILE", "")
    text_path = str(raw).strip()
    if not text_path:
        return TargetRegistry(TargetsFile())

    file_path = Path(text_path)
    try:
        raw_text = file_path.read_text(encoding="utf-8-sig")
        decoded = json.loads(
            raw_text,
            parse_constant=_nonfinite,
            object_pairs_hook=_reject_duplicate_keys,
        )
        config = TargetsFile.model_validate(decoded)
    except ValidationError as exc:
        raise TargetConfigError(
            f"Invalid targets configuration in '{file_path}': {_format_validation_error(exc)}"
        ) from exc
    except json.JSONDecodeError as exc:
        raise TargetConfigError(
            f"Malformed JSON in targets file '{file_path}': {exc.msg} (line {exc.lineno})."
        ) from exc
    except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError) as exc:
        raise TargetConfigError(
            f"Could not load targets file '{file_path}': {exc}"
        ) from exc

    return TargetRegistry(config)
