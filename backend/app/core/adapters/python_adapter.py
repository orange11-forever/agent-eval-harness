"""Resolve a local Python adapter named by the operator, outside the request payload."""

from __future__ import annotations

import importlib
import os
from collections.abc import Callable
from functools import partial
from typing import cast

from pydantic import JsonValue

from backend.app.core.simulator import AgentSession


class _InvalidSpecError(ValueError):
    """Raised when an adapter import spec does not match module:factory."""


def load_factory(
    spec: str, kwargs: dict[str, JsonValue] | None = None
) -> Callable[[], AgentSession]:
    """Import a callable agent factory from a 'module:factory' specification."""
    module_name, separator, attribute = spec.partition(":")
    if (
        not separator
        or not all(part.isidentifier() for part in module_name.split("."))
        or not attribute.isidentifier()
    ):
        raise _InvalidSpecError("Agent factory spec must be module:factory.")
    try:
        factory = getattr(importlib.import_module(module_name), attribute)
    except (ImportError, AttributeError) as exc:
        raise ValueError("The configured agent factory could not be imported.") from exc
    if not callable(factory):
        raise ValueError("The configured agent factory must be callable.")
    resolved = partial(factory, **kwargs) if kwargs else factory
    return cast(Callable[[], AgentSession], resolved)


def configured_factory() -> Callable[[], AgentSession]:
    """Load the operator-configured agent factory from HARNESS_AGENT_FACTORY."""
    try:
        return load_factory(os.getenv("HARNESS_AGENT_FACTORY", ""))
    except _InvalidSpecError as exc:
        raise ValueError(
            "Set HARNESS_AGENT_FACTORY to module:factory for a custom agent."
        ) from exc
